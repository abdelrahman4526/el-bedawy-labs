import os
from pathlib import Path
from flask import Blueprint, request, render_template, flash, url_for, redirect, current_app, abort, send_file
from flask_login import login_required

from models.models import Status, Inquiry, LabService
from services.domain.inquiry_service import InquiryService

inquiries_bp = Blueprint('inquiries', __name__, url_prefix='/inquiries')


def _attach_image_info(inquiry):
    """
    بتاخد أي inquiry وتحط عليه image_url و image_exists جاهزين للـ template.
    بتتعامل مع الحالتين: القديمة (مسار كامل كان متخزن قبل التصحيح)
    والجديدة (اسم ملف بس)، من غير أي تعديل على الداتابيز.
    """
    inquiry.image_url = None
    inquiry.image_exists = False

    if not inquiry.prescription_img:
        return inquiry

    # basename بتشتغل صح سواء القيمة مسار كامل قديم أو اسم ملف جديد
    if _image_path(inquiry) is not None:
        inquiry.image_exists = True
        inquiry.image_url = url_for("inquiries.prescription_image", inquiry_id=inquiry.id)

    return inquiry


@inquiries_bp.route('/')
@login_required
def list_inquiries():
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '').strip()
    status = request.args.get('status', '')

    inquiry_service = InquiryService()
    pagination, _ = inquiry_service.get_all_inquiries(
        page=page, per_page=10, search=search or None, status=status or None
    )
    if pagination is None:
        abort(503, description="تعذر تحميل الاستفسارات")
    for inq in pagination.items:
        _attach_image_info(inq)

    stats = inquiry_service.get_stats()

    return render_template(
        'inquiries/list.html',
        inquiries=pagination.items,
        pagination=pagination,
        search=search,
        status=status,
        statuses=Status,
        stats=stats,
    )


@inquiries_bp.route('/<int:inquiry_id>')
@login_required
def inquiry_detail(inquiry_id):
    inquiry_service = InquiryService(inquiry_id=inquiry_id)
    result = inquiry_service.get_inquiry()
    if not result.success:
        flash(result.message, 'error')
        return redirect(url_for('inquiries.list_inquiries'))

    _attach_image_info(result.inquiry)
    return render_template(
        'inquiries/detail.html',
        inquiry=result.inquiry,
        services=LabService.query.filter_by(laboratory_id=result.inquiry.laboratory_id).order_by(LabService.name).all(),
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

    if not selected_service_ids:
        flash('يرجى تحديد خدمة واحدة على الأقل.', 'error')
        return redirect(url_for('inquiries.inquiry_detail', inquiry_id=inquiry_id))


    inquiry_service = InquiryService(inquiry_id=inquiry_id)
    success, message = inquiry_service.confirm_and_reply(
        selected_service_ids
    )

    flash(message, 'success' if success else 'error')
    return redirect(url_for('inquiries.inquiry_detail', inquiry_id=inquiry_id))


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
