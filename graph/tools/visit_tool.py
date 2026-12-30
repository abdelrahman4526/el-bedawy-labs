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
    age: str,
    comes_from: str = "unknown",
    branch_id: int | None = None,
    location_url: str | None = None,
) -> SaveVisitResult:
    """
    Save a confirmed home visit booking and generate its booking ticket.

    Call only after collecting all required booking information
    and receiving explicit confirmation from the customer.

    age:
        The actual patient's age with its unit, required for every booking.
        Accept days, weeks, months, years or combinations as a string.
        Never invent, round or assign the requester's age to the patient.
        Never call this tool when the age is missing.

    location_url:
        Optional location link provided by the customer.
        Preserve the original URL exactly as received.
        Never invent or guess a location URL.
        Do not require it to complete the booking.
        Keep the written address in the address field.
    """
    if not age or not age.strip():
        return SaveVisitResult(success=False, message="برجاء إدخال سن المريض.")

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
            location_url=location_url,
            age=age,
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
