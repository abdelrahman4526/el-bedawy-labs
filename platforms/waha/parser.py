import logging


from schemas.incoming_message import IncomingMessage

logger = logging.getLogger(__name__)

# أنواع الرسائل اللي مش هنرد عليها (ريأكشنز، حذف رسالة، إلخ)
IGNORED_MSG_TYPES = {"e2e_notification", "notification_template", "revoked", "reaction"}


def _is_ignored_chat(chat_id: str) -> bool:
    """تجاهل الجروبات، الاستوري/الحالة، النشرات، والبرودكاست"""
    if not chat_id:
        return True
    return (
        "@g.us" in chat_id           # جروب
        or "@newsletter" in chat_id  # قناة/نشرة
        or "@broadcast" in chat_id   # برودكاست (يشمل status@broadcast)
    )


def parse_waha_message(
    payload: dict,
    page_id,
    platform_id,
    platform_name: str = "WhatsApp",
) -> IncomingMessage | None:
    try:
        if not isinstance(payload, dict):
            logger.debug("[WAHA PARSER] Payload is not a dict")
            return None

        if payload.get("fromMe"):
            logger.debug("[WAHA PARSER] Ignoring fromMe message")
            return None

        sender_id = payload.get("from")
        if not sender_id:
            logger.warning("WAHA payload received without 'from' field")
            return None

        if _is_ignored_chat(sender_id):
            logger.debug("Ignoring non-personal chat: %s", sender_id)
            return None

        raw_type = str(payload.get("type") or (payload.get("_data", {}) or {}).get("type") or "").lower()
        if raw_type in IGNORED_MSG_TYPES:
            logger.debug("Ignoring WAHA event type: %s", raw_type)
            return None


        has_media = bool(payload.get("hasMedia") or payload.get("media"))
        media = payload.get("media")
        msg_body = payload.get("body")

        if has_media and isinstance(media, dict) and media:
            mimetype = str(media.get("mimetype") or media.get("mime_type") or "").lower()

            if raw_type == "sticker":
                msg_type = "sticker"
            elif "image/" in mimetype or raw_type == "image":
                msg_type = "image"
            elif "video/" in mimetype or raw_type == "video":
                msg_type = "video"
            elif "audio/" in mimetype or raw_type in ("ptt", "audio", "voice"):
                msg_type = "voice"
            elif "application/pdf" in mimetype:
                msg_type = "document"
            else:
                msg_type = "file"

            logger.debug(
                "[WAHA PARSER] Parsed %s message sender_id=%s has_text=%s",
                msg_type, sender_id, bool(msg_body),
            )
            return IncomingMessage(
                sender_id=sender_id,
                page_id=page_id,
                platform_id=platform_id,
                platform_name=platform_name,
                msg_type=msg_type,
                text=msg_body,
                media=media,
            )

        if has_media:
            # Keep an unavailable-media event visible to the inbox.
            return IncomingMessage(sender_id=sender_id, page_id=page_id, platform_id=platform_id,
                                   platform_name=platform_name, msg_type={"ptt": "voice", "audio": "voice"}.get(raw_type, raw_type or "file"), text=msg_body, media=media or {})

        if msg_body and str(msg_body).strip():
            logger.debug(
                "[WAHA PARSER] Parsed text message sender_id=%s len=%d",
                sender_id, len(str(msg_body)),
            )
            return IncomingMessage(
                sender_id=sender_id,
                page_id=page_id,
                platform_id=platform_id,
                platform_name=platform_name,
                msg_type="text",
                text=msg_body,
            )

        return None

    except Exception:
        # مش بنسجل الـ payload كامل: ممكن يحتوي media base64 ضخم وبيانات عملاء
        logger.exception(
            "Fatal error in parse_waha_message (payload keys: %s)",
            list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__,
        )
        return None
