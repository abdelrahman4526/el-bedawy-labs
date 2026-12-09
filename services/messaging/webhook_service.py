import logging
from typing import Optional

from sqlalchemy import select

from models.models import Client, Message, db
from platforms.registry import get_handler
from platforms.facebook.handler import FacebookHandler
from platforms.facebook.parser import parse_facebook_message, parse_facebook_comment
from platforms.waha.handler import WahaHandler
from platforms.waha.parser import parse_waha_message
from schemas.incoming_message import IncomingMessage
from services.shared.subscription_service import SubscriptionService
from services.domain.page_service import PageService
from services.messaging.client_services import ClientService
from services.messaging.message_services import MessageService
from services.messaging.redis_queue import get_redis_client, enqueue_message
from notification_center import send_production_alert
from config import Config


logger = logging.getLogger(__name__)


# ── Canonical Platform Lookup ─────────────────────────────────────────────────

def get_platform_id_for_facebook() -> int:
    """platform_id معرّف في FacebookHandler (ولازم يطابق id المنصة في جدول platforms)."""
    return FacebookHandler.platform_id


def get_platform_id_for_whatsapp() -> int:
    """platform_id معرّف في WahaHandler (ولازم يطابق id المنصة في جدول platforms)."""
    return WahaHandler.platform_id


# ── Feedback Helper ───────────────────────────────────────────────────────────

def build_post_booking_feedback_message(reference_id: Optional[str]) -> str:
    """Post-booking feedback message with a link to reference_id, or a generic version without one."""
    base_url = (getattr(Config, "FEEDBACK_BASE_URL", None) or "").rstrip("/")
    if reference_id and base_url:
        url = f"{base_url}/feedback/{reference_id}"
        return f"يسعدنا تقييم تجربتك معنا من خلال الرابط التالي:\n{url}"
    return "يسعدنا تقييم تجربتك معنا ومشاركتنا رأيك لتحسين خدماتنا دائماً."


# ── Shared Helpers (used by both immediate replies and debounced agent replies) ──

def _fetch_page_and_check_quota(page_id: str, platform_id: int, log_prefix: str):
    """Compatibility helper for callers that only need AI access."""
    page = PageService.get_page_by_page_and_platform(
        page_id=page_id, platform_id=platform_id
    )
    if not page:
        logger.warning("[%s] Page not found | platform=%s page=%s", log_prefix, platform_id, page_id)
        return None
    return page if _has_ai_quota(page.laboratory_id, log_prefix) else None


def _has_ai_quota(laboratory_id: int, log_prefix: str) -> bool:
    allowed, reason = SubscriptionService.can_use_ai(laboratory_id)
    if not allowed:
        logger.info("[%s] AI skipped | lab=%s | reason=%s", log_prefix, laboratory_id, reason)
    return allowed


def _message_id(value):
    """Normalize an external ID without manufacturing an ID for a missing value."""
    if isinstance(value, dict):
        value = value.get("_serialized")
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value).strip() or None
    return None


def _sent_message_id(result):
    """Supported handler results: an external ID string or a response dict."""
    if isinstance(result, str):
        return _message_id(result)
    if not isinstance(result, dict) or result.get("success") is False or result.get("error"):
        return None
    return _message_id(result.get("message_id") or result.get("id"))


def _client_service(platform_id, page_id, sender_id):
    return ClientService(platform_id=platform_id, page_id=page_id, sender_id=sender_id)


def _message_service(platform_id, page_id, sender_id):
    return MessageService(platform_id=platform_id, page_id=page_id, sender_id=sender_id)


def _resolve_whatsapp_client_phone(platform_id, page_id, sender_id, handler):
    """Best-effort contact enrichment; never stop archiving or AI on lookup failure."""
    if platform_id != WahaHandler.platform_id or not isinstance(handler, WahaHandler):
        return

    try:
        client_service = _client_service(platform_id, page_id, sender_id)
        client = client_service.get_client()
        if client is None or client.phone_number:
            return

        phone_number = handler.resolve_phone_number(sender_id)
        if not phone_number:
            return

        # Refresh after network I/O, in case another event already populated it.
        # Only this contact lookup is in the current transaction: the message
        # has already been archived and committed by MessageService.
        db.session.rollback()
        client = client_service.get_client(refresh=True)
        if client is not None and not client.phone_number:
            client_service.get_or_create_client(phone_number=phone_number)
            logger.info("[WAHA PHONE] Customer phone saved")

    except Exception:
        db.session.rollback()
        logger.exception("[WAHA PHONE] Failed to save customer phone")


def _handover_active(platform_id, page_id, sender_id) -> bool:
    """Fresh read outside the request's MySQL REPEATABLE READ transaction.

    No rollback of handler.prepare() work and no lock held during network I/O.
    A missing client is treated as unavailable for AI sending.
    """
    with db.engine.connect() as connection:
        handover = connection.execute(
            select(Client.handover).where(
                Client.platform_id == platform_id,
                Client.page_id == page_id,
                Client.sender_id == sender_id,
            )
        ).scalar_one_or_none()
    return handover is None or bool(handover)


def _normalize_type(value):
    kind = str(value or "text").lower()
    return {"chat": "text", "ptt": "audio", "voice": "audio", "file": "document"}.get(kind, kind)[:20]


def _facebook_archive_data(raw: dict) -> dict:
    """One archive record per original Facebook event, not per parsed part."""
    raw = raw or {}
    attachments = []
    for attachment in raw.get("attachments") or []:
        if not isinstance(attachment, dict):
            continue
        payload = attachment.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        attachments.append({
            "type": _normalize_type(attachment.get("type")),
            "_media": payload,
        })
    kind = attachments[0]["type"] if len(attachments) == 1 else ("mixed" if attachments else "text")
    return {
        "message_id": _message_id(raw.get("mid")),
        "content": raw.get("text"),
        "message_type": kind,
        "attachments": attachments,
    }


def _waha_archive_data(raw: dict) -> dict:
    """Keep JSON media metadata; do not persist binary media in the message row."""
    kind = _normalize_type(raw.get("type"))
    media = raw.get("media") or {}
    attachments = []
    if raw.get("hasMedia") or media:
        if not isinstance(media, dict):
            media = {}
        attachments.append({
            "type": kind if kind != "text" else "media",
            "_media": media,
        })
        if kind == "text":
            mime = str(media.get("mimetype") or "")
            family = mime.split("/", 1)[0]
            kind = family if family in ("image", "audio", "video") else "document"
            attachments[0]["type"] = kind
    return {
        "message_id": _message_id(raw.get("id")),
        "content": raw.get("body"),
        "message_type": kind,
        "attachments": attachments,
    }


def _archive_attachments(service, handler, items):
    """Download original media and store private local attachment metadata."""
    attachments = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = _normalize_type(item.get("type") or "media")
        media = dict(item.get("_media") or item)
        try:
            if handler is None:
                raise RuntimeError("Platform handler unavailable")
            content = handler.download_media(media, media_type=kind)
            if not content:
                raise ValueError("Media download returned no bytes")
            mime = media.get("mimetype") or media.get("mime_type")
            # Messenger audio attachments can omit the MIME type.
            if not mime and kind == "audio":
                if content[4:8] == b"ftyp":
                    mime = "audio/mp4"
                elif content.startswith(b"\x1a\x45\xdf\xa3"):
                    mime = "audio/webm"
            attachments.append(service.save_media_file(
                content,
                filename=media.get("filename") or media.get("file_name"),
                mime_type=mime,
            ))
            logger.info("[MEDIA] Archived | type=%s", attachments[-1]["type"])
        except Exception as exc:
            logger.warning("[MEDIA] Archive failed | type=%s error=%s", kind, type(exc).__name__)
            attachments.append({"type": kind, "storage_status": "unavailable"})
    return attachments


def _cleanup_new_attachments(service, attachments):
    for item in attachments:
        if item.get("media_id"):
            service._delete_media_file(item)


def _save_incoming(message, platform_id, page_id, archive_data=None, *, handler=None) -> bool:
    """Archive original media before OCR, quota checks, handover or debounce."""
    _client_service(platform_id, page_id, message.sender_id).get_or_create_client()
    service = _message_service(platform_id, page_id, message.sender_id)
    data = dict(archive_data or {})
    external_id = data.get("message_id") or _message_id(getattr(message, "message_id", None))
    if external_id and service.get_message_by_external_id(external_id) is not None:
        return False
    if not external_id:
        logger.warning("[DISPATCH] No external ID; inbound deduplication unavailable")
    content = data.get("content")
    if content is None:
        content = getattr(message, "text", None)
    kind = data.get("message_type") or _normalize_type(getattr(message, "msg_type", None))
    items = data.get("attachments") or []
    if not items and getattr(message, "media", None):
        items = [{"type": kind, "_media": message.media}]
    attachments = _archive_attachments(service, handler, items)
    try:
        _, created = service.save_message(
            sender_type="customer",
            message_id=external_id,
            content=content,
            message_type=kind,
            attachments=attachments,
        )
    except Exception:
        _cleanup_new_attachments(service, attachments)
        raise
    if not created:
        _cleanup_new_attachments(service, attachments)
    else:
        _resolve_whatsapp_client_phone(platform_id, page_id, message.sender_id, handler)
    return created


def _record_outbound_echo(platform_id, page_id, sender_id, archive_data, *, handler=None):
    """An echo never triggers AI. An unknown sender is provisionally human.

    An AI send with the same external ID can reconcile an early echo below.
    Do not append provisional echoes to the AI memory here.
    """
    external_id = archive_data.get("message_id")
    if not external_id or not sender_id:
        logger.warning("[OUTBOUND ECHO] Missing recipient or external ID; skipping")
        return

    existing = Message.query.filter_by(
        platform_id=platform_id, page_id=page_id, message_id=external_id
    ).first()
    if existing is not None:
        # Keep the sender_type recorded by the original send path.
        return

    _client_service(platform_id, page_id, sender_id).get_or_create_client()
    service = _message_service(platform_id, page_id, sender_id)
    attachments = _archive_attachments(service, handler, archive_data.get("attachments") or [])
    try:
        _, created = service.save_message(
            sender_type="human",
            content=archive_data.get("content"),
            message_id=external_id,
            message_type=archive_data.get("message_type") or "text",
            attachments=attachments,
            delivery_status="sent",
        )
    except Exception:
        _cleanup_new_attachments(service, attachments)
        raise
    if not created:
        _cleanup_new_attachments(service, attachments)
    else:
        _resolve_whatsapp_client_phone(platform_id, page_id, sender_id, handler)


def _record_ai_send(platform_id, page_id, sender_id, result, content=None,
                    message_type="text", attachments=None) -> bool:
    service = _message_service(platform_id, page_id, sender_id)
    external_id = _sent_message_id(result)
    if not external_id:
        _cleanup_new_attachments(service, attachments or [])
        logger.warning(
            "[OUTBOUND] Send outcome has no confirmed message ID | platform=%s page=%s sender=%s",
            platform_id, page_id, sender_id,
        )
        # No blind retry, and no local row without a deduplication ID.
        return False

    try:
        message, created = service.save_message(
            sender_type="ai",
            content=content,
            message_id=external_id,
            message_type=message_type,
            attachments=attachments or [],
            delivery_status="sent",
        )
        # Reconcile a webhook echo that arrived before the handler returned.
        if not created:
            if message is None or message.sender_id != sender_id or message.direction != "outbound":
                logger.error("[OUTBOUND] External ID conflicts with another conversation: %s", external_id)
                _cleanup_new_attachments(service, attachments or [])
                return False

            message.sender_type = "ai"
            new_attachments = [
                item for item in (attachments or []) if item.get("media_id")
            ]
            existing_attachments = message.attachments or []
            if new_attachments:
                # An early platform echo may have saved an unavailable placeholder.
                has_saved_media = any(
                    isinstance(item, dict) and item.get("media_id")
                    for item in existing_attachments
                )
                if not has_saved_media:
                    message.attachments = new_attachments
                    message.message_type = message_type
                    db.session.commit()
                else:
                    # Keep the already archived media; remove the unused new copy.
                    db.session.commit()
                    existing_ids = {item.get("media_id") for item in existing_attachments
                                    if isinstance(item, dict)}
                    _cleanup_new_attachments(service, [
                        item for item in new_attachments
                        if item.get("media_id") not in existing_ids
                    ])
            else:
                db.session.commit()
        return True
    except Exception:
        db.session.rollback()
        logger.exception("[OUTBOUND] Accepted send could not be archived | id=%s", external_id)
        return False


def _explicit_send_failure(result) -> bool:
    return result is False or (
        isinstance(result, dict)
        and (result.get("success") is False or bool(result.get("error")))
    )


def _send_reply(handler, user_id: str, reply: Optional[str], booking_pdf,
                visit_reference: Optional[str] = None, *, platform_id: int, page_id: str):
    """Send and archive each confirmed AI outbound message.

    A legacy handler returning None may have sent successfully. Preserve the
    existing booking flow in that case, but do not claim the send was archived.
    Return True only when all attempted sends were confirmed and archived.
    """
    if not reply and not booking_pdf:
        return False

    if _handover_active(platform_id, page_id, user_id):
        return False

    all_archived = True
    if reply:
        result = handler.send(user_id, reply)
        if _explicit_send_failure(result):
            logger.warning("[OUTBOUND] Text send rejected")
            return False
        all_archived = _record_ai_send(platform_id, page_id, user_id, result, content=reply)

    if booking_pdf:
        if _handover_active(platform_id, page_id, user_id):
            return False
        result = handler.send_image(
            recipient_id=user_id, file_bytes=booking_pdf, filename="booking_ticket.png"
        )
        if _explicit_send_failure(result):
            logger.warning("[OUTBOUND] Ticket send rejected")
            return False
        # The ticket already exists as bytes. Save a private local copy for
        # Omnichannel instead of relying on the platform's outgoing media URL.
        attachments = [{"type": "image", "storage_status": "unavailable"}]
        media_saved = False
        if _sent_message_id(result):
            try:
                service = _message_service(platform_id, page_id, user_id)
                attachment = service.save_media_file(
                    booking_pdf,
                    filename="booking_ticket.png",
                    mime_type="image/png",
                )
                attachments = [attachment]
                media_saved = True
                logger.info("[MEDIA] Booking ticket archived | sender=%s", user_id)
            except Exception:
                logger.exception("[MEDIA] Could not archive sent booking ticket")

        archived = _record_ai_send(
            platform_id, page_id, user_id, result,
            message_type="image",
            attachments=attachments,
        )
        all_archived = all_archived and archived and media_saved

        if _handover_active(platform_id, page_id, user_id):
            return False
        feedback = build_post_booking_feedback_message(visit_reference)
        result = handler.send(user_id, feedback)
        if _explicit_send_failure(result):
            logger.warning("[OUTBOUND] Feedback send rejected")
            return False
        archived = _record_ai_send(platform_id, page_id, user_id, result, content=feedback)
        all_archived = all_archived and archived

    return all_archived


# ── Message Dispatcher ────────────────────────────────────────────────────────

def dispatch_incoming_message(
    message: IncomingMessage,
    page_id: str,
    platform_id: int,
    laboratory_id: int,
    app,
    *,
    archive_data: dict | None = None,
    additional_messages=(),
):
    """Archive the original event once; then prepare and queue its parsed parts."""
    with app.app_context():
        try:
            page = PageService.get_page_by_page_and_platform(
                page_id=page_id, platform_id=platform_id
            )
            if not page:
                logger.warning("[DISPATCH] Page not found | platform=%s page=%s", platform_id, page_id)
                return
            if page.laboratory_id != laboratory_id:
                logger.warning("[DISPATCH] Laboratory mismatch | platform=%s page=%s", platform_id, page_id)
                return
            if message.page_id != page_id or message.platform_id != platform_id:
                logger.warning("[DISPATCH] Message conversation mismatch")
                return

            handler = get_handler(platform_id, page)
            if not _save_incoming(message, platform_id, page_id, archive_data, handler=handler):
                logger.info("[DISPATCH] Duplicate inbound message | sender=%s", message.sender_id)
                return

            if _handover_active(platform_id, page_id, message.sender_id):
                logger.info("[DISPATCH] Handover active; message archived without AI")
                return

            if not _has_ai_quota(page.laboratory_id, "DISPATCH"):
                return

            for part in (message, *additional_messages):
                if (part.sender_id != message.sender_id or part.page_id != page_id
                        or part.platform_id != platform_id):
                    logger.warning("[DISPATCH] Skipping mismatched parsed part")
                    continue
                if _handover_active(platform_id, page_id, part.sender_id):
                    break
                result = handler.prepare(part)
                if not result:
                    continue
                if _handover_active(platform_id, page_id, part.sender_id):
                    break

                if result.mode == "immediate":
                    handler.send_typing(part.sender_id)
                    _send_reply(
                        handler, part.sender_id, result.text, result.extra,
                        platform_id=platform_id, page_id=page_id,
                    )
                elif result.mode == "agent_text":
                    handler.send_typing(part.sender_id)
                    enqueue_message(
                        get_redis_client(),
                        platform_id=platform_id,
                        page_id=page_id,
                        sender_id=part.sender_id,
                        platform_name=handler.platform_name,
                        text=result.text,
                        received_at=getattr(part, "received_at", None),
                        image_result=result.image_result,
                    )

        except Exception as e:
            db.session.rollback()
            logger.exception("[DISPATCH] Error handling message: %s", e)
            try:
                send_production_alert(
                    subject="Webhook Message Dispatch Error",
                    body_or_error=e,
                    context={
                        "page_id": page_id,
                        "platform_id": platform_id,
                        "laboratory_id": laboratory_id,
                        "error": str(e),
                    },
                )
            except Exception:
                logger.exception("[DISPATCH] Failed to send production alert")
        finally:
            db.session.remove()


# ── Platform Webhook Processors ───────────────────────────────────────────────

def _process_facebook_entry(entry: dict, fb_platform_id: int, app):
    """Process one Facebook entry (one Page): its messaging events and its feed changes."""
    page_id = str(entry.get("id", "")).strip()
    if not page_id:
        return

    page = PageService.get_page_by_page_and_platform(page_id=page_id, platform_id=fb_platform_id)
    if not page:
        logger.warning("[FB WEBHOOK] Unknown page_id=%s for platform_id=%s", page_id, fb_platform_id)
        return

    # Read plain values once: dispatch_incoming_message calls db.session.remove(),
    # which can detach `page` on some Flask-SQLAlchemy versions.
    page_id_str = page.page_id
    laboratory_id = page.laboratory_id
    handler = get_handler(fb_platform_id, page)
    platform_name = handler.platform_name

    # 1. Direct messaging events, including outbound echoes.
    for messaging in entry.get("messaging", []):
        raw_message = messaging.get("message") or {}
        if raw_message.get("is_echo"):
            recipient_id = str((messaging.get("recipient") or {}).get("id") or "").strip()
            echo_page = str((messaging.get("sender") or {}).get("id") or "").strip()
            if echo_page == page_id_str and recipient_id:
                _record_outbound_echo(
                    fb_platform_id, page_id_str, recipient_id,
                    _facebook_archive_data(raw_message), handler=handler,
                )
            continue

        messages = list(parse_facebook_message(
            messaging=messaging,
            page_id=page_id_str,
            platform_id=fb_platform_id,
            platform_name=platform_name,
        ) or [])
        if messages:
            dispatch_incoming_message(
                message=messages[0],
                page_id=page_id_str,
                platform_id=fb_platform_id,
                laboratory_id=laboratory_id,
                app=app,
                archive_data=_facebook_archive_data(raw_message),
                additional_messages=messages[1:],
            )

    # 2. Page feed changes (Facebook Comments)
    for change in entry.get("changes", []):
        comment_info = parse_facebook_comment(change)
        if comment_info and comment_info.get("comment_id"):
            comment_id = comment_info["comment_id"]
            target_page_id = comment_info.get("page_id") or page_id_str
            logger.debug("[FB WEBHOOK] Processing comment: %s", comment_id)
            if str(target_page_id) != page_id_str:
                logger.warning("[FB WEBHOOK] Comment page mismatch")
                continue
            # dispatch_incoming_message removes its SQLAlchemy session.
            # Reload the Page before constructing a comment handler.
            comment_page = PageService.get_page_by_page_and_platform(
                page_id=page_id_str, platform_id=fb_platform_id
            )
            if comment_page:
                get_handler(fb_platform_id, comment_page).handle_comment(
                    comment_id=comment_id, page_id=page_id_str
                )


def process_facebook_payload(payload: dict, app):
    """Background worker for Facebook webhook events: isolates each entry by Page ID, routes messages and comments."""
    with app.app_context():
        entries = payload.get("entry", [])
        try:
            fb_platform_id = get_platform_id_for_facebook()

            for entry in entries:
                # A failure in one page must not drop the remaining entries in the batch
                try:
                    _process_facebook_entry(entry, fb_platform_id, app)
                except Exception as e:
                    db.session.rollback()
                    entry_id = entry.get("id") if isinstance(entry, dict) else None
                    logger.exception("[FB WEBHOOK] Entry processing error page_id=%s: %s", entry_id, e)
                    send_production_alert(
                        subject="Facebook Webhook Entry Exception",
                        body_or_error=e,
                        context={
                            "platform": "Facebook",
                            "page_id": entry_id,
                            "error": str(e),
                        },
                    )

        except Exception as e:
            logger.exception("[FB WEBHOOK] Worker processing error: %s", e)
            send_production_alert(
                subject="Facebook Webhook Worker Exception",
                body_or_error=e,
                context={
                    "platform": "Facebook",
                    "entries_count": len(entries),
                    "error": str(e),
                },
            )
        finally:
            db.session.remove()


def process_waha_payload(payload_data: dict, app):
    """
    Background worker for WAHA WhatsApp events. Resolves the receiving tenant strictly via me.lid/me.id
    with exact matching only (no fallback, no fuzzy matching) to keep tenants isolated.
    """
    with app.app_context():
        try:
            event = payload_data.get("event")
            if event and event not in ("message", "message.any"):
                return
            me_info = payload_data.get("me") or {}
            receiving_lid = me_info.get("lid") or me_info.get("id")

            if not receiving_lid:
                logger.warning("[WAHA WEBHOOK] Payload received without me.lid or me.id. Dropping message for tenant safety.")
                return

            whatsapp_platform_id = get_platform_id_for_whatsapp()
            receiving_lid_str = str(receiving_lid).strip()
            clean_lid = receiving_lid_str.split("@")[0]

            # Exact matching only: no fuzzy matching, no wildcard LIKE, no arbitrary fallback
            page = PageService.get_page_by_page_and_platform(
                page_id=receiving_lid_str,
                platform_id=whatsapp_platform_id,
            )
            if not page and clean_lid != receiving_lid_str:
                page = PageService.get_page_by_page_and_platform(
                    page_id=clean_lid,
                    platform_id=whatsapp_platform_id,
                )

            if not page:
                logger.warning(
                    "[WAHA WEBHOOK] Unknown receiving_lid=%s. No matching Page registered for WhatsApp platform=%s. "
                    "Halting message processing to ensure strict tenant isolation.",
                    receiving_lid_str, whatsapp_platform_id,
                )
                return

            page_id_str = page.page_id
            laboratory_id = page.laboratory_id
            handler = get_handler(whatsapp_platform_id, page)

            inner_payload = payload_data.get("payload", {})
            if not inner_payload:
                return

            if inner_payload.get("fromMe") is True:
                recipient_id = str(inner_payload.get("to") or "").strip()
                if recipient_id and not recipient_id.endswith(("@g.us", "@broadcast", "@newsletter")):
                    _record_outbound_echo(
                        whatsapp_platform_id, page_id_str, recipient_id,
                        _waha_archive_data(inner_payload), handler=handler,
                    )
                return

            msg = parse_waha_message(
                payload=inner_payload,
                page_id=page_id_str,
                platform_id=whatsapp_platform_id,
                platform_name=handler.platform_name,
            )

            if msg:
                dispatch_incoming_message(
                    message=msg,
                    page_id=page_id_str,
                    platform_id=whatsapp_platform_id,
                    laboratory_id=laboratory_id,
                    app=app,
                    archive_data=_waha_archive_data(inner_payload),
                )

        except Exception as e:
            db.session.rollback()
            logger.exception("[WAHA WEBHOOK] Worker processing error: %s", e)
            send_production_alert(
                subject="WAHA Webhook Worker Exception",
                body_or_error=e,
                context={
                    "platform": "WhatsApp",
                    "event": payload_data.get("event"),
                    "has_payload": bool(payload_data.get("payload")),
                    "error": str(e),
                },
            )
        finally:
            db.session.remove()