import logging
import math

from schemas.incoming_message import IncomingMessage


logger = logging.getLogger(__name__)


IGNORED_MSG_TYPES = {
    "e2e_notification",
    "notification_template",
    "revoked",
    "reaction",
}


def _is_ignored_chat(chat_id: str) -> bool:
    """Ignore groups, newsletters, status and broadcasts."""

    if not chat_id:
        return True

    return (
        "@g.us" in chat_id
        or "@newsletter" in chat_id
        or "@broadcast" in chat_id
    )


# ==================================================
# LOCATION HELPERS
# ==================================================

def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _extract_location_url(payload: dict) -> str | None:
    """
    Extract WhatsApp location coordinates and convert
    them into a Google Maps URL.

    Supports common WAHA engine payload structures.
    """

    raw_data = _as_dict(payload.get("_data"))
    raw_message = _as_dict(raw_data.get("message"))
    message = _as_dict(payload.get("message"))

    candidates = [
        _as_dict(payload.get("location")),
        _as_dict(payload.get("locationMessage")),
        _as_dict(raw_data.get("location")),
        _as_dict(raw_data.get("locationMessage")),
        _as_dict(raw_message.get("locationMessage")),
        _as_dict(message.get("locationMessage")),
        raw_data,
        payload,
    ]

    coordinate_pairs = [
        ("latitude", "longitude"),
        ("lat", "lng"),
        ("lat", "lon"),
        ("degreesLatitude", "degreesLongitude"),
    ]

    for candidate in candidates:

        for lat_key, lng_key in coordinate_pairs:

            latitude = candidate.get(lat_key)
            longitude = candidate.get(lng_key)

            if latitude is None or longitude is None:
                continue

            if isinstance(latitude, bool) or isinstance(longitude, bool):
                continue

            try:
                latitude = float(latitude)
                longitude = float(longitude)

            except (TypeError, ValueError, OverflowError):
                continue

            if not (
                math.isfinite(latitude)
                and math.isfinite(longitude)
            ):
                continue

            if not (
                -90 <= latitude <= 90
                and -180 <= longitude <= 180
            ):
                continue

            return (
                "https://www.google.com/maps"
                f"?q={latitude},{longitude}"
            )

    return None


# ==================================================
# WAHA MESSAGE PARSER
# ==================================================

def parse_waha_message(
    payload: dict,
    page_id,
    platform_id,
    platform_name: str = "WhatsApp",
) -> IncomingMessage | None:

    try:

        if not isinstance(payload, dict):
            logger.debug(
                "[WAHA PARSER] Payload is not a dict"
            )
            return None

        if payload.get("fromMe"):
            logger.debug(
                "[WAHA PARSER] Ignoring fromMe message"
            )
            return None

        sender_id = payload.get("from")

        if not sender_id:
            logger.warning(
                "WAHA payload received without 'from' field"
            )
            return None

        if _is_ignored_chat(sender_id):
            logger.debug(
                "Ignoring non-personal chat: %s",
                sender_id,
            )
            return None

        raw_data = _as_dict(payload.get("_data"))

        raw_type = str(
            payload.get("type")
            or raw_data.get("type")
            or ""
        ).lower()

        if raw_type in IGNORED_MSG_TYPES:
            logger.debug(
                "Ignoring WAHA event type: %s",
                raw_type,
            )
            return None

        # ==================================================
        # LOCATION MESSAGE
        # ==================================================

        raw_message = _as_dict(raw_data.get("message"))
        message_data = _as_dict(payload.get("message"))

        is_location = (
            raw_type in ("location", "locationmessage")
            or isinstance(payload.get("location"), dict)
            or isinstance(payload.get("locationMessage"), dict)
            or isinstance(raw_data.get("location"), dict)
            or isinstance(raw_data.get("locationMessage"), dict)
            or isinstance(raw_message.get("locationMessage"), dict)
            or isinstance(message_data.get("locationMessage"), dict)
        )

        if is_location:

            location_url = _extract_location_url(payload)

            if not location_url:

                logger.warning(
                    "[WAHA LOCATION] Invalid or missing coordinates "
                    "| sender_id=%s | payload_keys=%s | raw_data_keys=%s",
                    sender_id,
                    list(payload.keys()),
                    list(raw_data.keys()),
                )

                return IncomingMessage(
                    sender_id=sender_id,
                    page_id=page_id,
                    platform_id=platform_id,
                    platform_name=platform_name,
                    msg_type="text",
                    text=(
                        "حاول العميل إرسال موقعه، "
                        "لكن تعذر قراءة إحداثيات الموقع."
                    ),
                )

            logger.info(
                "[WAHA LOCATION] Location converted to Maps URL "
                "| sender_id=%s",
                sender_id,
            )

            return IncomingMessage(
                sender_id=sender_id,
                page_id=page_id,
                platform_id=platform_id,
                platform_name=platform_name,
                msg_type="text",
                text=(
                    "العميل أرسل موقعه الجغرافي عبر واتساب:\n"
                    f"{location_url}"
                ),
            )

        # ==================================================
        # MEDIA MESSAGE
        # ==================================================

        has_media = bool(
            payload.get("hasMedia")
            or payload.get("media")
        )

        media = payload.get("media")
        msg_body = payload.get("body")

        if has_media and isinstance(media, dict) and media:

            mimetype = str(
                media.get("mimetype")
                or media.get("mime_type")
                or ""
            ).lower()

            if raw_type == "sticker":
                msg_type = "sticker"

            elif "image/" in mimetype or raw_type == "image":
                msg_type = "image"

            elif "video/" in mimetype or raw_type == "video":
                msg_type = "video"

            elif (
                "audio/" in mimetype
                or raw_type in ("ptt", "audio", "voice")
            ):
                msg_type = "voice"

            elif "application/pdf" in mimetype:
                msg_type = "document"

            else:
                msg_type = "file"

            logger.debug(
                "[WAHA PARSER] Parsed %s message "
                "sender_id=%s has_text=%s",
                msg_type,
                sender_id,
                bool(msg_body),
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

        # ==================================================
        # UNAVAILABLE MEDIA
        # ==================================================

        if has_media:

            return IncomingMessage(
                sender_id=sender_id,
                page_id=page_id,
                platform_id=platform_id,
                platform_name=platform_name,
                msg_type={
                    "ptt": "voice",
                    "audio": "voice",
                }.get(raw_type, raw_type or "file"),
                text=msg_body,
                media=media or {},
            )

        # ==================================================
        # TEXT MESSAGE
        # ==================================================

        if msg_body and str(msg_body).strip():

            logger.debug(
                "[WAHA PARSER] Parsed text message "
                "sender_id=%s len=%d",
                sender_id,
                len(str(msg_body)),
            )

            return IncomingMessage(
                sender_id=sender_id,
                page_id=page_id,
                platform_id=platform_id,
                platform_name=platform_name,
                msg_type="text",
                text=msg_body,
            )

        logger.debug(
            "[WAHA PARSER] Unsupported or empty message "
            "| type=%s",
            raw_type,
        )

        return None

    except Exception:

        logger.exception(
            "Fatal error in parse_waha_message "
            "(payload keys: %s)",
            list(payload.keys())
            if isinstance(payload, dict)
            else type(payload).__name__,
        )

        return None