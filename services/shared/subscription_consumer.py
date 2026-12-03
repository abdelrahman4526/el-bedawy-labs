import logging

from models.models import db
from services.domain.page_service import PageService
from notification_center import send_production_alert
from services.shared.subscription_service import SubscriptionService

logger = logging.getLogger(__name__)


def consume_subscription(message, usage: dict = None, count: int = None) -> None:
    """يخصم من رصيد اشتراك المعمل بناءً على عدد الرسائل المستهلكة والتكلفة."""
    try:
        page = PageService.get_page_by_page_and_platform(
            page_id=message.page_id,
            platform_id=message.platform_id,
        )

        if not page:
            logger.warning(
                "[consume_subscription] No page found for page_id=%s platform_id=%s",
                message.page_id, message.platform_id,
            )
            return

        subscription = SubscriptionService.get_by_page(page)

        if not subscription:
            logger.warning(
                "[consume_subscription] No subscription found for laboratory_id=%s",
                page.laboratory_id,
            )
            return

        laboratory_id = page.laboratory_id
        if count is not None:
            messages_to_deduct = count
        else:
            breakdown = (usage or {}).get("breakdown") or {}
            used_ocr = "ocr_vision_usage" in breakdown
            messages_to_deduct = 2 if used_ocr else 1

        cost = (usage or {}).get("total_cost_usd", 0.0)

        success = SubscriptionService.consume(
            subscription,
            count=messages_to_deduct,
            cost=cost,
        )

        if not success:
            logger.warning(
                "[BILLING] Failed to deduct usage | lab_id=%s",
                laboratory_id,
            )
            return

        msg_type = getattr(message, "type", None) or getattr(message, "msg_type", "text")
        sender_id = getattr(message, "sender_id", "unknown")
        logger.info(
            "[BILLING] Deducted %d unit(s) | type=%s | sender_id=%s | lab_id=%s",
            messages_to_deduct, msg_type, sender_id, laboratory_id,
        )

    except Exception as e:
        db.session.rollback()
        logger.exception("[consume_subscription] Error deducting messages: %s", e)
        try:
            send_production_alert(
                subject="Subscription Consumption Failure",
                body_or_error=e,
                context={
                    "page_id": getattr(message, "page_id", None),
                    "platform_id": getattr(message, "platform_id", None),
                    "sender_id": getattr(message, "sender_id", None),
                    "usage": usage,
                },
            )
        except Exception:
            logger.exception("[consume_subscription] Failed to send production alert")
