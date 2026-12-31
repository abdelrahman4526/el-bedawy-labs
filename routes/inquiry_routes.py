import os
from pathlib import Path
from flask import Blueprint, request, render_template, flash, url_for, redirect, current_app, abort, send_file
from flask_login import login_required, current_user

from models.models import Status, Inquiry, LabService
from services.domain.inquiry_service import InquiryService

inquiries_bp = Blueprint('inquiries', __name__, url_prefix='/inquiries')


def _attach_image_info(inquiry):
    """Support both historical full paths and new stored file names."""
    inquiry.image_url = None
    inquiry.image_exists = False

    if not inquiry.prescription_img:
        return inquiry

    if _image_path(inquiry) is not None:
        inquiry.image_exists = True
        inquiry.image_url = url_for("inquiries.prescription_image", inquiry_id=inquiry.id)

    return inquiry


def _list_filters():
    """Keep explicit URL filters usable in pagination and detail-page navigation."""
    branch_raw = request.args.get('branch_id', '').strip()
    if branch_raw:
        if (not branch_raw.isascii() or not branch_raw.isdecimal()
                or len(branch_raw) > 10 or not 1 <= int(branch_raw) <= 2147483647):
            abort(400, description="الفرع غير صالح")
    platform = request.args.get('platform', '').strip().lower()
    if platform not in ('', 'facebook', 'whatsapp'):
        abort(400, description="المنصة غير صالحة")
    status = request.args.get('status', '')
    if status and status not in {s.value for s in Status}:
        status = ''
    return {
        'page': max(1, request.args.get('page', 1, type=int)),
        'search': request.args.get('search', '').strip()[:200],
        'status': status,
        'platform': platform,
        'branch_id': int(branch_raw) if branch_raw else '',
    }


def _return_filters():
    return _list_filters() if any(key in request.args for key in ('branch_id', 'platform', 'search', 'status', 'page')) else {}


@inquiries_bp.route('/')
@login_required
def list_inquiries():
    filters = _list_filters()
    inquiry_service = InquiryService()
    try:
        catalog = inquiry_service.get_source_catalog()
    except Exception:
        current_app.logger.exception("Failed to load inquiry source catalog")
        abort(503, description="تعذر تحميل مصادر الروشتات")
    query_filters = dict(
        search=filters['search'] or None,
        platform=filters['platform'] or None,
        branch_id=filters['branch_id'] or None,
        source_catalog=catalog,
    )
    pagination, _ = inquiry_service.get_all_inquiries(
        page=filters['page'], per_page=10,
        status=filters['status'] or None, **query_filters
    )
    if pagination is None:
        abort(503, description="تعذر تحميل الاستفسارات")
    if pagination.page > max(1, pagination.pages):
        return redirect(url_for('inquiries.list_inquiries',
                                **{**filters, 'page': max(1, pagination.pages)}))

    for inq in pagination.items:
        _attach_image_info(inq)
        inquiry_service.attach_source_info(inq, catalog)

    stats = inquiry_service.get_stats(**query_filters)
    branches = catalog['branches']
    if filters['branch_id'] and not any(b['id'] == filters['branch_id'] for b in branches):
        # Do not silently broaden a saved filter when the branch has been removed.
        branches = branches + [{
            'id': filters['branch_id'], 'name': 'الفرع المختار غير متاح', 'address': '',
        }]

    return render_template(
        'inquiries/list.html',
        inquiries=pagination.items,
        pagination=pagination,
        search=filters['search'],
        status=filters['status'],
        statuses=Status,
        stats=stats,
        platform=filters['platform'],
        branch_id=filters['branch_id'],
        branches=branches,
        filters=filters,
        filter_storage_key=f"elbedawy:inquiries:source:v1:{current_user.get_id()}",
    )


@inquiries_bp.route('/<int:inquiry_id>')
@login_required
def inquiry_detail(inquiry_id):
    inquiry_service = InquiryService(inquiry_id=inquiry_id)
    result = inquiry_service.get_inquiry()
    if not result.success:
        flash(result.message, 'error')
        return redirect(url_for('inquiries.list_inquiries', **_return_filters()))

    _attach_image_info(result.inquiry)
    try:
        inquiry_service.attach_source_info(result.inquiry, inquiry_service.get_source_catalog())
    except Exception:
        current_app.logger.exception("Failed to resolve inquiry origin")
        inquiry_service.attach_source_info(result.inquiry, {'mapping': {}, 'names': {}, 'addresses': {}})
    return render_template(
        'inquiries/detail.html',
        inquiry=result.inquiry,
        services=LabService.query.filter_by(laboratory_id=result.inquiry.laboratory_id).order_by(LabService.name).all(),
        filters=_return_filters(),
    )


@inquiries_bp.route('/<int:inquiry_id>/status', methods=['POST'])
@login_required
def update_inquiry_status(inquiry_id):
    new_status = request.form.get('status')
    inquiry_service = InquiryService(inquiry_id=inquiry_id)
    result = inquiry_service.update_status(new_status)
    flash(result.message, 'success' if result.success else 'error')
    return redirect(request.referrer or url_for('inquiries.list_inquiries'))


@inquiries_bp.route('/<int:inquiry_id>/confirm', methods=['POST'])
@login_required
def confirm_inquiry(inquiry_id):
    selected_service_ids = request.form.getlist('selected_services')
    filters = _return_filters()

    if not selected_service_ids:
        flash('يرجى تحديد خدمة واحدة على الأقل.', 'error')
        return redirect(url_for('inquiries.inquiry_detail', inquiry_id=inquiry_id, **filters))

    inquiry_service = InquiryService(inquiry_id=inquiry_id)
    success, message = inquiry_service.confirm_and_reply(
        selected_service_ids
    )

    flash(message, 'success' if success else 'error')
    return redirect(url_for('inquiries.inquiry_detail', inquiry_id=inquiry_id, **filters))


def _image_path(inquiry):
    if not inquiry.prescription_img or inquiry.deleted_at:
        return None
    filename = inquiry.prescription_img.replace('\\', '/').rsplit('/', 1)[-1]
    if not filename or filename in ('.', '..'):
        return None
    for directory in (current_app.config.get('PRESCRIPTION_UPLOAD_ROOT') or
                      os.path.join(current_app.instance_path, 'prescriptions'),
                      os.path.join(current_app.root_path, 'static', 'uploads')):
        base = Path(directory).resolve()
        path = (base / filename).resolve()
        if path.parent == base and path.is_file() and path.stat().st_size:
            return path
    return None


@inquiries_bp.get('/<int:inquiry_id>/image')
@login_required
def prescription_image(inquiry_id):
    inquiry = Inquiry.query.get_or_404(inquiry_id)
    path = _image_path(inquiry)
    if path is None:
        abort(404)
    allowed = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.gif': 'image/gif'}
    mime = allowed.get(path.suffix.lower())
    if not mime:
        abort(404)
    response = send_file(path, mimetype=mime, conditional=True, max_age=0)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response
