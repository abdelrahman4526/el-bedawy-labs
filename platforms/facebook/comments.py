import logging

from notification_center import send_production_alert
from platforms.http_client import safe_post


logger = logging.getLogger(__name__)


DEFAULT_PUBLIC_REPLY = (
    "شكرًا لاهتمام حضرتك، تم التواصل معك عبر "
    "الرسائل الخاصة لمتابعة استفسارك."
)

DEFAULT_PRIVATE_REPLY = (
    "أهلاً وسهلاً بحضرتك في Revy AI 💙 "
    "يسعدنا تواصلك معانا، نقدر نساعد حضرتك في إيه؟"
)

FALLBACK_PUBLIC_REPLY = (
    "شكرًا لاهتمام حضرتك، يرجى التواصل معنا "
    "عبر الرسائل الخاصة لمتابعة استفسارك."
)


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ==================================================
# LIKE COMMENT
# ==================================================

def like_comment(
    comment_id: str,
    base_url: str,
    headers: dict,
    page_id: str,
):
    """Add a Like to the customer's comment."""

    logger.debug(
        "[FB LIKE COMMENT] comment_id=%s",
        comment_id,
    )

    response = safe_post(
        f"{base_url}/{comment_id}/likes",
        label="Facebook Like Comment",
        page_id=page_id,
        alert=False,
        headers=headers,
        timeout=(5, 10),
    )

    if response is not None and response.ok:
        logger.info(
            "[FB LIKE SUCCESS] comment_id=%s",
            comment_id,
        )
    else:
        logger.warning(
            "[FB LIKE FAILED] comment_id=%s status=%s",
            comment_id,
            response.status_code
            if response is not None else None,
        )

    return response


# ==================================================
# PUBLIC COMMENT REPLY
# ==================================================

def reply_to_comment(
    comment_id: str,
    base_url: str,
    headers: dict,
    page_id: str,
    static_message: str = DEFAULT_PUBLIC_REPLY,
):
    """Send a public reply to the customer's comment."""

    logger.debug(
        "[FB COMMENT REPLY] comment_id=%s",
        comment_id,
    )

    response = safe_post(
        f"{base_url}/{comment_id}/comments",
        label="Facebook Comment Reply",
        page_id=page_id,
        json={"message": static_message},
        headers=headers,
    )

    if response is not None and response.ok:
        logger.info(
            "[FB PUBLIC REPLY SUCCESS] comment_id=%s",
            comment_id,
        )
    else:
        logger.warning(
            "[FB PUBLIC REPLY FAILED] comment_id=%s status=%s",
            comment_id,
            response.status_code
            if response is not None else None,
        )

    return response


# ==================================================
# PRIVATE REPLY
# ==================================================

def send_private_reply(
    page_id: str,
    page_access_token: str,
    comment_id: str,
    text: str,
    base_url: str,
) -> dict:
    """Send a private message to the comment author."""

    logger.debug(
        "[FB PRIVATE REPLY] comment_id=%s page_id=%s",
        comment_id,
        page_id,
    )

    response = safe_post(
        f"{base_url}/{page_id}/messages",
        label="Facebook Private Reply",
        page_id=page_id,
        json={
            "recipient": {
                "comment_id": comment_id,
            },
            "message": {
                "text": text,
            },
            "messaging_type": "RESPONSE",
        },
        headers=_auth_headers(page_access_token),
    )

    if response is None:
        logger.warning(
            "[FB PRIVATE REPLY FAILED] connection error"
        )

        return {
            "status": 500,
            "ok": False,
            "data": "connection error",
        }

    try:
        data = response.json()

    except ValueError:
        data = {
            "raw": response.text[:500],
        }

    if response.ok:
        logger.info(
            "[FB PRIVATE REPLY SUCCESS] comment_id=%s",
            comment_id,
        )
    else:
        logger.warning(
            "[FB PRIVATE REPLY FAILED] comment_id=%s status=%s",
            comment_id,
            response.status_code,
        )

    return {
        "status": response.status_code,
        "ok": response.ok,
        "data": data,
    }


# ==================================================
# ERROR HANDLER
# ==================================================

def _handle_error(
    step: str,
    error: Exception,
    comment_id: str,
    page_id: str,
    alert: bool = True,
):
    logger.exception(
        "[FB COMMENT ERROR] step=%s comment_id=%s page_id=%s",
        step,
        comment_id,
        page_id,
    )

    if alert:
        try:
            send_production_alert(
                subject=f"Facebook Comment {step} Failure",
                body_or_error=error,
                context={
                    "comment_id": comment_id,
                    "page_id": page_id,
                    "step": step,
                },
            )
        except Exception:
            logger.exception("[FB ALERT FAILED]")


# ==================================================
# MAIN COMMENT HANDLER
# ==================================================

def handle_comment(
    comment_id: str,
    page_id: str,
    base_url: str,
    token: str,
):
    """
    Handle Facebook comments:

    1. Like the comment.
    2. Send a private reply.
    3. Send a public reply.

    Each operation is handled independently.
    """

    headers = _auth_headers(token)
    private_reply_sent = False

    logger.info(
        "[FB HANDLE COMMENT] Started | comment_id=%s page_id=%s",
        comment_id,
        page_id,
    )

    # 1. Like Comment
    try:
        like_comment(
            comment_id=comment_id,
            base_url=base_url,
            headers=headers,
            page_id=page_id,
        )

    except Exception as e:
        _handle_error(
            step="LIKE",
            error=e,
            comment_id=comment_id,
            page_id=page_id,
            alert=False,
        )

    # 2. Private Reply
    try:
        private_result = send_private_reply(
            page_id=page_id,
            page_access_token=token,
            comment_id=comment_id,
            text=DEFAULT_PRIVATE_REPLY,
            base_url=base_url,
        )

        private_reply_sent = private_result.get("ok", False)

    except Exception as e:
        _handle_error(
            step="PRIVATE_REPLY",
            error=e,
            comment_id=comment_id,
            page_id=page_id,
        )

    # 3. Public Reply
    try:
        public_message = (
            DEFAULT_PUBLIC_REPLY
            if private_reply_sent
            else FALLBACK_PUBLIC_REPLY
        )

        reply_to_comment(
            comment_id=comment_id,
            base_url=base_url,
            headers=headers,
            page_id=page_id,
            static_message=public_message,
        )

    except Exception as e:
        _handle_error(
            step="PUBLIC_REPLY",
            error=e,
            comment_id=comment_id,
            page_id=page_id,
        )

    logger.info(
        "[FB HANDLE COMMENT] Completed | comment_id=%s",
        comment_id,
    )