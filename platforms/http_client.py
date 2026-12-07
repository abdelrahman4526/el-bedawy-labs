import logging

import requests

from notification_center import send_production_alert

logger = logging.getLogger(__name__)

# Shared session for Facebook Graph API, WAHA and media downloads.
session = requests.Session()

DEFAULT_TIMEOUT = (5, 15)


def _send_alert(subject, body_or_error, context):
    """An alert failure must not interrupt the original request handling."""
    try:
        send_production_alert(
            subject=subject,
            body_or_error=body_or_error,
            context=context,
        )
    except Exception as exc:
        logger.error(
            "[HTTP ALERT] Notification failed | error_type=%s",
            type(exc).__name__,
        )


def safe_post(
    url: str,
    *,
    label: str,
    page_id=None,
    recipient_id=None,
    alert: bool = True,
    **request_kwargs,
):
    """Return the HTTP Response, or None when the request fails."""
    request_kwargs.setdefault("timeout", DEFAULT_TIMEOUT)

    # Do not expose URLs, tokens, customer identifiers or response bodies.
    context = {
        "platform": label,
        "page_id": page_id,
    }

    try:
        response = session.post(url, **request_kwargs)
    except Exception as exc:
        error_type = type(exc).__name__
        logger.error(
            "[%s] Connection failed | page_id=%s | error_type=%s",
            label, page_id, error_type,
        )
        if alert:
            _send_alert(
                subject=f"{label} Connection Exception",
                body_or_error=f"HTTP request failed: {error_type}",
                context=context,
            )
        return None

    if not response.ok:
        logger.error(
            "[%s] HTTP %s | page_id=%s",
            label, response.status_code, page_id,
        )
        if alert:
            _send_alert(
                subject=f"{label} API HTTP Error",
                body_or_error=f"HTTP {response.status_code}",
                context=context,
            )

    return response
