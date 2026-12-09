import logging

from models.models import db
from services.domain.laboratory_service import LaboratoryService
from services.messaging.client_services import ClientService
from services.domain.homevisit_service import HomevisitService
from services.domain.inquiry_service import InquiryService
from services.domain.tests_service import TestsService
from services.shared.subscription_service import SubscriptionService


logger = logging.getLogger(__name__)


def _safe(label: str, fn, default=0):
    try:
        return fn()

    except Exception:
        db.session.rollback()

        logger.exception(
            "[DashboardService] %s failed",
            label,
        )

        return default


class DashboardService:

    def __init__(self, laboratory_id=None):
        self.laboratory_id = laboratory_id

    def _resolve_laboratory_id(self):

        if self.laboratory_id is not None:
            return self.laboratory_id

        laboratory = LaboratoryService.get_first_laboratory()

        return laboratory.id if laboratory else None

    def _get_subscription_data(self, lab_id) -> dict:

        sub_service = SubscriptionService(
            laboratory_id=lab_id
        )

        subscription = sub_service.subscription

        if not subscription:
            return {}

        return {
            "subscription": subscription,
            "subscription_status": sub_service.get_status(),
            "usage_percentage": sub_service.usage_percentage(),
            "remaining_messages": sub_service.messages_remaining(),
        }

    def get_summary_data(self) -> dict:

        lab_id = _safe(
            "resolve laboratory",
            self._resolve_laboratory_id,
            default=None,
        )

        data = {
            "subscription": None,
            "subscription_status": None,
            "usage_percentage": 0,
            "remaining_messages": 0,

            "clients_count": _safe(
                "clients count",
                lambda: ClientService.get_total_clients_count(),
            ),

            "booking_stats": {
                "total": _safe(
                    "homevisits count",
                    lambda: HomevisitService.get_total_homevisits_count(),
                ),
            },

            "pending_inquiries_count": _safe(
                "pending inquiries count",
                lambda: InquiryService.get_pending_inquiries_count(),
            ),

            "tests_count": _safe(
                "tests count",
                lambda: TestsService.get_total_tests_count(),
            ),
        }

        if lab_id is not None:

            subscription_data = _safe(
                "subscription data",
                lambda: self._get_subscription_data(lab_id),
                default={},
            )

            data.update(subscription_data)

        return data