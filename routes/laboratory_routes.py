from models.models import Branch, db
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from flask import Blueprint, render_template, request, flash, redirect, url_for
from flask_login import login_required
from services.domain.laboratory_service import LaboratoryService

laboratory_bp = Blueprint('laboratory', __name__, url_prefix='/laboratories')

@laboratory_bp.route('/')
@login_required
def list_laboratories():
    lab_service = LaboratoryService()
    laboratories, _ = lab_service.get_all_laboratories()
    return render_template('laboratory/list.html', laboratories=laboratories or [])

@laboratory_bp.route('/create', methods=['GET', 'POST'])
@login_required
def create_laboratory():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        info = request.form.get('info', '').strip()

        lab_service = LaboratoryService()
        lab, msg = lab_service.create_laboratory(name, info)
        
        if lab:
            flash(msg, 'success')
            return redirect(url_for('laboratory.list_laboratories'))
        
        flash(msg, 'error') 

    return render_template('laboratory/create.html')

@laboratory_bp.route('/<int:lab_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_laboratory(lab_id):
    lab_service = LaboratoryService(lab_id=lab_id)
    lab, msg = lab_service.get_laboratory()
    if not lab:
        flash(msg, 'error')
        return redirect(url_for('laboratory.list_laboratories'))

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        info = request.form.get('info', '').strip()

        updated_lab, update_msg = lab_service.update_laboratory(name=name, info=info)
        if updated_lab:
            flash(update_msg, 'success')
            return redirect(url_for('laboratory.list_laboratories'))
        
        flash(update_msg, 'error')

    return render_template('laboratory/edit.html', lab=lab)


def _branch_fields():
    values = {k: request.form.get(k, '').strip() for k in ('address', 'phone', 'working_hours', 'whatsapp_number')}
    if not values['address'] or any(len(values[k]) > limit for k, limit in
            {'address': 200, 'phone': 50, 'working_hours': 200, 'whatsapp_number': 64}.items()):
        raise ValueError('بيانات الفرع غير صحيحة')
    return {k: v or None for k, v in values.items()}


@laboratory_bp.get('/branches')
@login_required
def list_branches():
    lab_id = request.args.get('lab_id', type=int) or LaboratoryService().get_current_laboratory_id()
    lab, _ = LaboratoryService(lab_id=lab_id).get_laboratory()
    if not lab:
        flash('أضف المعمل أولاً', 'warning')
        return redirect(url_for('laboratory.create_laboratory'))
    search = request.args.get('search', '').strip()
    query = Branch.query.filter_by(laboratory_id=lab.id)
    if search:
        query = query.filter(or_(Branch.address.contains(search, autoescape=True), Branch.phone.contains(search, autoescape=True)))
    pagination = query.order_by(Branch.id).paginate(page=max(1, request.args.get('page', 1, type=int)), per_page=10, error_out=False)
    return render_template('branches/list.html', laboratory=lab, branches=pagination.items, pagination=pagination, search=search,
        total_branches=Branch.query.filter_by(laboratory_id=lab.id).count(),
        branches_with_phone_count=Branch.query.filter_by(laboratory_id=lab.id).filter(Branch.phone.isnot(None), Branch.phone != "").count())


@laboratory_bp.route('/branches/create', methods=['GET', 'POST'])
@login_required
def create_branch():
    lab_id = request.args.get('lab_id', type=int) or LaboratoryService().get_current_laboratory_id()
    lab, _ = LaboratoryService(lab_id=lab_id).get_laboratory()
    if not lab:
        return redirect(url_for('laboratory.create_laboratory'))
    if request.method == 'POST':
        try:
            db.session.add(Branch(laboratory_id=lab.id, **_branch_fields()))
            db.session.commit()
            flash('تم إضافة الفرع', 'success')
            return redirect(url_for('laboratory.list_branches', lab_id=lab.id))
        except (ValueError, IntegrityError):
            db.session.rollback()
            flash('بيانات الفرع غير صحيحة أو رقم واتساب مكرر', 'danger')
    return render_template('branches/create.html', laboratory=lab)


@laboratory_bp.route('/branches/<int:branch_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_branch(branch_id):
    branch = Branch.query.get_or_404(branch_id)
    if request.method == 'POST':
        try:
            for key, value in _branch_fields().items():
                setattr(branch, key, value)
            db.session.commit()
            flash('تم تعديل الفرع', 'success')
            return redirect(url_for('laboratory.list_branches', lab_id=branch.laboratory_id))
        except (ValueError, IntegrityError):
            db.session.rollback()
            flash('بيانات الفرع غير صحيحة أو رقم واتساب مكرر', 'danger')
    return render_template('branches/edit.html', branch=branch)


@laboratory_bp.post('/branches/<int:branch_id>/delete')
@login_required
def delete_branch(branch_id):
    branch = Branch.query.get_or_404(branch_id)
    lab_id = branch.laboratory_id
    if branch.pages or branch.homevisits:
        flash('لا يمكن حذف فرع مرتبط بصفحات أو حجوزات', 'warning')
    else:
        try:
            db.session.delete(branch)
            db.session.commit()
            flash('تم حذف الفرع', 'success')
        except IntegrityError:
            db.session.rollback()
            flash('الفرع مرتبط ببيانات أخرى', 'danger')
    return redirect(url_for('laboratory.list_branches', lab_id=lab_id))
