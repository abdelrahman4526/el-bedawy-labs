import hmac
import logging
import secrets
from datetime import timezone

from flask import (Blueprint, abort, current_app, jsonify, render_template,
                   request, send_file, session, url_for)
from flask_login import login_required
from sqlalchemy import and_, or_, case, func

from models.models import Branch, Client, Lab, Message, Page, Platform, db
from services.messaging.client_services import ClientService
from services.messaging.message_services import MessageService, PartialDispatchError

logger = logging.getLogger(__name__)
omnichannel_bp = Blueprint('omnichannel', __name__, url_prefix='/omnichannel')


def _scope(allow_empty=False):
    # Same single-tenant policy as LaboratoryService.get_current_laboratory_id().
    lab = Lab.query.order_by(Lab.id.asc()).first()
    if lab is None:
        if allow_empty:
            return None
        abort(404)
    return lab.id


def _clients(lab_id):
    return Client.query.join(Page, and_(
        Client.platform_id == Page.platform_id, Client.page_id == Page.page_id
    )).filter(Page.laboratory_id == lab_id)


def _client(lock=False):
    platform_id = request.args.get('platform_id', type=int)
    page_id = request.args.get('page_id', '')
    sender_id = request.args.get('sender_id', '')
    if platform_id is None or not page_id or not sender_id:
        abort(400)
    query = _clients(_scope()).filter(Client.platform_id == platform_id,
                                    Client.page_id == page_id,
                                    Client.sender_id == sender_id)
    if lock:
        query = query.populate_existing().with_for_update()
    client = query.first()
    if client is None:
        abort(404)
    return client


def _service(client):
    return MessageService(client.platform_id, client.page_id, client.sender_id)


def _iso(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _serialize_client(client, platform_name=None, branch_id=None, branch_address=None):
    return dict(platform_id=client.platform_id, page_id=client.page_id,
                sender_id=client.sender_id, phone_number=client.phone_number, name=client.name,
                platform_name=platform_name or str(client.platform_id),
                branch_id=branch_id, branch_name=branch_address,
                handover=bool(client.handover), unread_count=client.unread_count or 0,
                last_message_at=_iso(client.last_message_at))


def _serialize_message(message):
    attachments = []
    for item in message.attachments or []:
        if not isinstance(item, dict) or not item.get('media_id'):
            continue
        attachments.append(dict(
            media_id=item['media_id'], type=item.get('type'),
            file_name=item.get('file_name') or 'attachment',
            mime_type=item.get('mime_type'), file_size=item.get('file_size'),
            url=url_for('omnichannel.media', message_id=message.id, media_id=item['media_id']),
        ))
    return dict(id=message.id, sender_type=message.sender_type,
                direction=message.direction, content=message.content,
                message_type=message.message_type, delivery_status=message.delivery_status,
                created_at=_iso(message.created_at), attachments=attachments)


@omnichannel_bp.before_request
@login_required
def protect_inbox():
    if request.method == 'POST':
        expected = session.get('omnichannel_csrf', '')
        supplied = request.headers.get('X-Inbox-CSRF', '')
        if not expected or not hmac.compare_digest(expected, supplied):
            abort(403)


@omnichannel_bp.after_request
def private_response(response):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@omnichannel_bp.get('/')
def index():
    token = session.get('omnichannel_csrf')
    if not token:
        token = session['omnichannel_csrf'] = secrets.token_urlsafe(32)
    return render_template('omnichannel/list.html', inbox_csrf=token,
                           inbox_branch_scope=_scope(allow_empty=True))


@omnichannel_bp.get('/api/conversations')
def conversations():
    lab_id = _scope(allow_empty=True)
    if lab_id is None:
        return jsonify(items=[], page=1, has_next=False, total=0, platforms=[], branches=[], has_unassigned_branch=False, setup_required=True,
                       counts=dict(all=0, human=0, ai=0, unread=0))
    # The source Page, not the customer phone or booking, determines the branch.
    # The lab condition prevents exposing a wrongly linked branch from another lab.
    branch_join = and_(Branch.id == Page.branch_id, Branch.laboratory_id == lab_id)
    query = _clients(lab_id).join(Platform, Platform.id == Client.platform_id).outerjoin(
        Branch, branch_join
    )
    branches = Branch.query.filter(Branch.laboratory_id == lab_id).order_by(
        Branch.id.asc()
    ).all()
    has_unassigned_branch = db.session.query(Page.page_id).outerjoin(
        Branch, branch_join
    ).filter(Page.laboratory_id == lab_id, Branch.id.is_(None)).first() is not None
    search = request.args.get('q', '').strip()[:100]
    if search:
        query = query.filter(or_(Client.sender_id.contains(search, autoescape=True),
                                 Client.phone_number.contains(search, autoescape=True),
                                 Client.name.contains(search, autoescape=True)))
    platform_id = request.args.get('platform_id', type=int)
    if platform_id is not None:
        query = query.filter(Client.platform_id == platform_id)
    branch_filter = request.args.get('branch_id', '').strip()
    if branch_filter == 'unassigned':
        query = query.filter(Branch.id.is_(None))
    elif branch_filter:
        if not branch_filter.isascii() or not branch_filter.isdecimal() or len(branch_filter) > 10:
            abort(400)
        branch_id = int(branch_filter)
        if not 1 <= branch_id <= 2147483647:
            abort(400)
        query = query.filter(Branch.id == branch_id)
    # Counts respect branch, search and platform, but not active mode or pagination.
    counts_row = query.with_entities(
        func.count(),
        func.coalesce(func.sum(case((Client.handover.is_(True), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Client.handover.is_(False), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Client.unread_count > 0, 1), else_=0)), 0),
    ).one()
    counts = dict(zip(('all', 'human', 'ai', 'unread'), map(int, counts_row)))
    mode = request.args.get('mode', 'all')
    if mode == 'unread':
        query = query.filter(Client.unread_count > 0)
    elif mode == 'human':
        query = query.filter(Client.handover.is_(True))
    elif mode == 'ai':
        query = query.filter(Client.handover.is_(False))
    page = max(1, request.args.get('page', 1, type=int))
    query = query.add_columns(Platform.name, Branch.id, Branch.address).order_by(
        Client.last_message_at.desc(), Client.platform_id.asc(),
        Client.page_id.asc(), Client.sender_id.asc()
    )
    total = query.count()
    rows = query.offset((page - 1) * 40).limit(40).all()
    platforms = db.session.query(Platform.id, Platform.name).join(
        Page, Page.platform_id == Platform.id
    ).filter(Page.laboratory_id == lab_id).distinct().order_by(Platform.name).all()
    return jsonify(items=[
                       _serialize_client(client, name, branch_id, branch_address)
                       for client, name, branch_id, branch_address in rows
                   ],
                   page=page, has_next=page * 40 < total, total=total, counts=counts,
                   platforms=[dict(id=p.id, name=p.name) for p in platforms],
                   branches=[dict(id=b.id, name=b.address) for b in branches],
                   has_unassigned_branch=has_unassigned_branch)


@omnichannel_bp.get('/api/messages')
def messages():
    client = _client()
    service = _service(client)
    before = request.args.get('before', type=int)
    after = request.args.get('after', type=int)
    if before is not None and after is not None:
        abort(400)
    if before is not None or after is not None:
        # Keyset pagination avoids moving offset pages while new messages arrive.
        query = Message.query.filter_by(platform_id=client.platform_id,
                                        page_id=client.page_id, sender_id=client.sender_id)
        if before is not None:
            anchor = service.get_message_by_id(before)
            if anchor is None:
                abort(404)
            query = query.filter(or_(Message.created_at < anchor.created_at,
                and_(Message.created_at == anchor.created_at, Message.id < anchor.id)))
            rows = query.order_by(Message.created_at.desc(), Message.id.desc()).limit(51).all()
            has_more = len(rows) > 50
            rows = list(reversed(rows[:50]))
        else:
            rows = query.filter(Message.id > after).order_by(Message.id.asc()).limit(51).all()
            has_more = len(rows) > 50
            rows = rows[:50]
    else:
        pagination = service.get_messages(page_num=1, per_page=50)
        rows = list(reversed(pagination.items))
        has_more = pagination.has_next
    platform = db.session.get(Platform, client.platform_id)
    branch = client.page.branch if client.page else None
    if branch is not None and branch.laboratory_id != client.page.laboratory_id:
        branch = None
    return jsonify(client=_serialize_client(
                       client, platform.name if platform else None,
                       branch.id if branch else None, branch.address if branch else None
                   ),
                   items=[_serialize_message(row) for row in rows], has_more=has_more)


@omnichannel_bp.post('/api/contact-name')
def contact_name():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or 'name' not in body:
        return jsonify(error='بيانات الاسم غير صحيحة'), 400
    value = body['name']
    if value is not None and not isinstance(value, str):
        return jsonify(error='الاسم غير صحيح'), 400
    value = (value or '').strip()
    if len(value) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return jsonify(error='الاسم غير صحيح أو أطول من 120 حرفًا'), 400
    client = _client(lock=True)
    try:
        client.name = value or None
        db.session.commit()
        return jsonify(name=client.name)
    except Exception:
        db.session.rollback()
        logger.exception('[Omnichannel] Contact name update failed')
        return jsonify(error='تعذر حفظ الاسم'), 500


@omnichannel_bp.post('/api/handover')
def handover():
    client = _client()
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or type(body.get('handover')) is not bool:
        return jsonify(error='حالة التحكم غير صحيحة'), 400
    service = ClientService(platform_id=client.platform_id, page_id=client.page_id,
                            sender_id=client.sender_id)
    service.update_handover(body['handover'])
    db.session.refresh(client)
    return jsonify(handover=bool(client.handover))


@omnichannel_bp.post('/api/read')
def mark_read():
    body = request.get_json(silent=True) or {}
    seen = body.get('seen_id') if isinstance(body, dict) else None
    if type(seen) is not int or seen < 1:
        abort(400)
    client = _client(lock=True)
    # Do not clear unread messages arriving after the last displayed message.
    latest = db.session.query(db.func.max(Message.id)).filter_by(
        platform_id=client.platform_id, page_id=client.page_id,
        sender_id=client.sender_id, direction='inbound').scalar()
    if latest is None or latest <= seen:
        client.unread_count = 0
    db.session.commit()
    return jsonify(unread_count=client.unread_count)


@omnichannel_bp.post('/api/send')
def send_message():
    client = _client()
    text = request.form.get('text', '').strip()
    file = request.files.get('file')
    max_bytes = int(current_app.config.get('MESSAGE_MEDIA_MAX_BYTES', 25 * 1024 * 1024))
    if len(text) > 10000:
        return jsonify(error='الرسالة طويلة جدًا'), 400
    data = file.stream.read(max_bytes + 1) if file and file.filename else None
    if data is not None and len(data) > max_bytes:
        return jsonify(error='حجم الملف أكبر من الحد المسموح'), 413
    if not text and not data:
        return jsonify(error='اكتب رسالة أو اختر ملفًا'), 400
    try:
        rows = _service(client).send_agent_message(text=text, file_bytes=data,
                filename=file.filename if file else None, mime_type=file.mimetype if file else None)
        return jsonify(items=[_serialize_message(row) for row in rows])
    except PartialDispatchError as exc:
        db.session.rollback()
        return jsonify(error='تم إرسال جزء من الرسالة. راجع المحادثة قبل إعادة الإرسال.',
                       partial=True, items=[_serialize_message(row) for row in exc.sent_messages]), 409
    except Exception:
        db.session.rollback()
        logger.exception('[Omnichannel] Manual send failed')
        return jsonify(error='تعذر تأكيد الإرسال. راجع المحادثة قبل المحاولة مرة أخرى.'), 502


@omnichannel_bp.get('/media/<int:message_id>/<media_id>')
def media(message_id, media_id):
    # Authorize message ownership before resolving any on-disk path.
    row = Message.query.join(Page, and_(Message.platform_id == Page.platform_id,
        Message.page_id == Page.page_id)).filter(Page.laboratory_id == _scope(),
                                                Message.id == message_id).first()
    if row is None:
        abort(404)
    try:
        result = MessageService(row.platform_id, row.page_id, row.sender_id).get_media(message_id, media_id)
    except ValueError:
        abort(404)
    if not result:
        abort(404)
    path, attachment = result
    mime = attachment.get('mime_type') or 'application/octet-stream'
    inline = mime.startswith(('audio/', 'video/')) or mime in (
        'image/jpeg', 'image/png', 'image/webp', 'image/gif')
    return send_file(path, mimetype=mime if inline else 'application/octet-stream',
                     download_name=attachment.get('file_name') or path.name,
                     as_attachment=not inline, conditional=True, max_age=0)
