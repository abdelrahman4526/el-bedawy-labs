import logging
from dataclasses import dataclass

from langchain_core.tools import tool

from services.domain.homevisit_service import HomevisitService


logger = logging.getLogger(__name__)


@dataclass
class SaveVisitResult:
    success: bool
    reference_id: str | None = None
    image_bytes: bytes | None = None
    message: str | None = None


@tool
def save_visit_tool(
    name: str,
    phone_number: str,
    date: str,
    details: str,
    address: str,
    time: str,
    comes_from: str = "unknown",
    branch_id: int | None = None,
) -> SaveVisitResult:
    """
    Save a confirmed home visit booking and generate its booking ticket.

    Call only after collecting all required booking information
    and receiving explicit confirmation from the customer.
    """

    try:
        result = HomevisitService().save_homevisit(
            name=name,
            phone=phone_number,
            date=date,
            details=details,
            address=address,
            time=time,
            comes_from=comes_from,
            branch_id=branch_id,
        )

        return SaveVisitResult(
            success=True,
            reference_id=result.reference_id,
            image_bytes=result.image_bytes,
        )

    except Exception:
        logger.exception(
            "[VISIT TOOL] Failed to save home visit"
        )

        return SaveVisitResult(
            success=False,
            message="حدث خطأ أثناء حفظ الحجز.",
        )