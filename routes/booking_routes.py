from flask import Blueprint, request, render_template, redirect, url_for, flash, send_file
from flask_login import login_required
from models.models import Branch, Status
from services.domain.homevisit_service import HomevisitService

bookings_bp = Blueprint('bookings', __name__, url_prefix='/bookings')


@bookings_bp.route('/')
@login_required
def list_bookings():
    page = request.args.get('page', 1, type=int)
    search = request.args.get('search', '').strip()
    status = request.args.get('status', '')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    branch_id = request.args.get('branch_id', type=int)

    branches = Branch.query.order_by(Branch.address.asc(), Branch.id.asc()).all()

    booking_service = HomevisitService()
    pagination, _ = booking_service.display_homevisits(
        page=page, search=search, status=status, date_from=date_from,
        date_to=date_to, branch_id=branch_id,
    )
    return render_template(
        'bookings/list.html', pagination=pagination, bookings=pagination.items,
        stats=HomevisitService.get_stats(branch_id), all_statuses=Status,
        status_filter=status, search=search, status=status, date_from=date_from,
        date_to=date_to, branch_id=branch_id, branches=branches, Status=Status,
    )


@bookings_bp.route('/<int:booking_id>')
@login_required
def booking_detail(booking_id):
    booking = HomevisitService(homevisit_id=booking_id).homevisit
    if not booking:
        flash("الحجز غير موجود.", 'danger')
        return redirect(url_for('bookings.list_bookings'))
    return render_template('bookings/detail.html', visit=booking, all_statuses=Status, Status=Status)


@bookings_bp.route('/update_status/<int:booking_id>', methods=['POST'])
@login_required
def update_booking_status(booking_id):
    try:
        status_enum = Status(request.form.get('status_val') or request.form.get('status'))
    except ValueError:
        flash("حالة غير صحيحة", 'danger')
        return redirect(url_for('bookings.list_bookings'))
    booking_service = HomevisitService(homevisit_id=booking_id)
    updated, message = booking_service.update_homevisit_status(status_enum)
    flash(message, 'success' if updated else 'danger')
    return redirect(request.referrer or url_for('bookings.list_bookings'))


@bookings_bp.route('/export')
@login_required
def export_bookings():
    output = HomevisitService().export_to_excel(
        search=request.args.get('search', '').strip(), status=request.args.get('status', ''),
        date_from=request.args.get('date_from', ''), date_to=request.args.get('date_to', ''),
        branch_id=request.args.get('branch_id', type=int),
    )
    return send_file(output, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name='bookings.xlsx')


@bookings_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_booking():
    if request.method == 'POST':
        result = HomevisitService.create_homevisit(
            name=request.form.get('name', '').strip(),
            phone_number=request.form.get('phone_number', '').strip(),
            date=request.form.get('date'), time=request.form.get('time'),
            address=request.form.get('address'), details=request.form.get('details'),
            age=request.form.get('age'),
            location_url=request.form.get('location_url'),
            comes_from='manual',
        )
        flash(result.message, 'success' if result.success else 'danger')
        if result.success:
            return redirect(url_for('bookings.list_bookings'))
    return render_template('bookings/create.html')


@bookings_bp.route('/<int:booking_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_booking(booking_id):
    visit = HomevisitService(homevisit_id=booking_id).homevisit
    if visit is None:
        flash('الحجز غير موجود', 'danger')
        return redirect(url_for('bookings.list_bookings'))
    if request.method == 'POST':
        optional_fields = {
            key: request.form.get(key)
            for key in ('age', 'location_url')
            if key in request.form
        }
        result = HomevisitService.update_homevisit(
            booking_id, name=request.form.get('name'),
            phone_number=request.form.get('phone_number'), date=request.form.get('date'),
            time=request.form.get('time'), address=request.form.get('address'),
            details=request.form.get('details'), **optional_fields,
        )
        flash(result.message, 'success' if result.success else 'danger')
        if result.success:
            return redirect(url_for('bookings.booking_detail', booking_id=booking_id))
    return render_template('bookings/edit.html', visit=visit, all_statuses=Status)


@bookings_bp.route('/<int:booking_id>/delete', methods=['POST'])
@login_required
def delete_booking(booking_id):
    result = HomevisitService.delete_homevisit(booking_id)
    flash(result.message, 'success' if result.success else 'danger')
    return redirect(url_for('bookings.list_bookings'))
