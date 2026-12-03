import logging
import time

from graph.graph import get_agent_graph
from graph.response import AgentResponse
from notification_center import (
    send_production_alert,
    send_visit_confirmation_email,
)
from schemas.incoming_message import IncomingMessage
from services.messaging.client_service import ClientService
from services.domain.page_service import PageService
from utils.history_utils import format_chat_history
from utils.request_profiler import RequestProfiler
from utils.usage_calculator import (
    calc_total_usage,
    check_and_alert_high_token_usage,
)


logger = logging.getLogger(__name__)

FALLBACK_REPLY = (
    "عذرًا، حدث خطأ غير متوقع. "
    "يرجى المحاولة مرة أخرى بعد لحظات."
)


# ============================================================
# AGENT RUNNER
# ============================================================

def run_agent(
    message: IncomingMessage,
    ocr_usage: dict | None = None,
    laboratory_id: int | None = None,
) -> tuple[str | None, bytes | None, str | None]:
    """
    Run the agent graph and return:
        (response, booking_pdf, booking_reference)

    If handover is active:
        (None, None, None)
    """

    t_start = time.perf_counter()
    t0 = time.perf_counter()

    client_service = ClientService(
        platform_id=message.platform_id,
        page_id=message.page_id,
        sender_id=message.sender_id,
    )

    client = client_service.get_or_create_client()

    # --------------------------------------------------------
    # HANDOVER CHECK
    # --------------------------------------------------------

    if client_service.is_handover():

        logger.info(
            "[run_agent] AI skipped | handover active | "
            "sender_id=%s | page_id=%s | platform_id=%s",
            message.sender_id,
            message.page_id,
            message.platform_id,
        )

        return None, None, None

    # --------------------------------------------------------
    # LABORATORY LOOKUP
    # --------------------------------------------------------

    if laboratory_id is None:
        laboratory_id = _lookup_laboratory_id(message)

    lookup_duration = time.perf_counter() - t0

    RequestProfiler.record_stage(
        "client_lookup",
        lookup_duration,
    )

    RequestProfiler.record_external(
        "mysql_client_lookup",
        lookup_duration,
    )

    # --------------------------------------------------------
    # LOAD AI MEMORY
    # --------------------------------------------------------

    t0 = time.perf_counter()

    history_rows = client_service.get_chat_history(limit=8)

    RequestProfiler.record_stage(
        "chat_history_load",
        time.perf_counter() - t0,
    )

    _log_incoming(message, client, history_rows)

    state = _build_state(
        message,
        client,
        laboratory_id,
        history_rows,
    )

    # --------------------------------------------------------
    # RUN AGENT GRAPH
    # --------------------------------------------------------

    try:

        result = get_agent_graph().invoke(state)

        response_obj = AgentResponse.from_result(result)

    except Exception as e:

        logger.exception(
            "[run_agent] Graph execution failed | "
            "sender_id=%s platform=%s",
            message.sender_id,
            message.platform_name,
        )

        try:

            send_production_alert(
                subject="Agent Graph Execution Failure",
                body_or_error=e,
                context={
                    "sender_id": message.sender_id,
                    "platform": message.platform_name,
                    "page_id": message.page_id,
                },
            )

        except Exception:

            logger.exception(
                "[run_agent] Failed to send production alert"
            )

        return FALLBACK_REPLY, None, None

    # --------------------------------------------------------
    # RECORD USAGE AND SAVE AI MEMORY
    # --------------------------------------------------------

    t0 = time.perf_counter()

    usage = _record_usage(
        message,
        result,
        ocr_usage,
    )

    _save_exchange(
        client_service,
        client,
        message,
        result,
        response_obj,
    )

    RequestProfiler.record_stage(
        "db_save",
        time.perf_counter() - t0,
    )

    # --------------------------------------------------------
    # BOOKING CONFIRMATION EMAIL
    # --------------------------------------------------------

    _send_booking_email(result)

    # --------------------------------------------------------
    # PREPARE RESPONSE
    # --------------------------------------------------------

    booking_ref = (
        result.get("booking_reference")
        or result.get("visit_reference")
    )

    duration = time.perf_counter() - t_start

    _log_completed(
        message,
        result,
        response_obj,
        usage,
        booking_ref,
        duration=duration,
    )

    return (
        response_obj.response,
        result.get("booking_pdf"),
        booking_ref,
    )


# ============================================================
# LABORATORY LOOKUP
# ============================================================

def _lookup_laboratory_id(
    message: IncomingMessage,
) -> int | None:

    page = PageService.get_page_by_page_and_platform(
        page_id=message.page_id,
        platform_id=message.platform_id,
    )

    return page.laboratory_id if page else None


# ============================================================
# BUILD AGENT STATE
# ============================================================

def _build_state(
    message: IncomingMessage,
    client,
    laboratory_id,
    history_rows,
) -> dict:
    """Build the initial state passed to the agent graph."""

    return {
        # Conversation identifiers
        "page_id": message.page_id,
        "sender_id": message.sender_id,
        "platform_id": message.platform_id,

        "platform_name": (
            message.platform_name
            or str(message.platform_id)
        ),

        # Conversation context
        "user_message": message.text or "",
        "summary": client.summary or "",
        "last_bot_message": client.last_bot_message or "",
        "chat_history": history_rows or [],

        # Laboratory
        "laboratory_id": laboratory_id,

        # Agent routing
        "intent": None,
        "response": None,

        # Usage tracking
        "intent_usage": None,
        "retrieval_usage": None,
        "lab_info_usage": None,
        "booking_usage": None,
        "complaint_usage": None,
        "direct_usage": None,
        "inquiry_usage": None,

        # Booking
        "booking_reference": None,
        "booking_saved": None,
        "booking_data": None,

        # Complaint
        "complaint_saved": None,

        # Inquiry
        "inquiry_saved": None,
    }


# ============================================================
# USAGE TRACKING
# ============================================================

def _record_usage(
    message: IncomingMessage,
    result: dict,
    ocr_usage: dict | None,
) -> dict | None:
    """
    Calculate total usage and alert when token usage
    exceeds the configured threshold.
    """

    try:

        usage = calc_total_usage(
            result,
            ocr_usage=ocr_usage,
        )

        if usage:

            check_and_alert_high_token_usage(
                usage,
                context={
                    "sender_id": message.sender_id,

                    "platform": (
                        message.platform_name
                        or str(message.platform_id)
                    ),

                    "page_id": message.page_id,
                    "user_message": message.text or "",
                },
                threshold=40000,
            )

        return usage

    except Exception:

        logger.exception(
            "[run_agent] Usage calculation failed | sender_id=%s",
            message.sender_id,
        )

        return None


# ============================================================
# SAVE AI MEMORY
# ============================================================

def _save_exchange(
    client_service,
    client,
    message,
    result,
    response_obj,
) -> None:
    """
    Save the conversation exchange to the client's AI memory.

    This is not the full omnichannel message archive.
    Full messages are managed separately by MessageService.
    """

    try:

        client_service.save_chat_exchange(
            user_message=message.text or "",
            bot_reply=response_obj.response,
            summary=result.get("summary") or client.summary,
            sender_type="ai",
        )

    except Exception:

        logger.exception(
            "[run_agent] save_chat_exchange failed | sender_id=%s",
            message.sender_id,
        )


# ============================================================
# BOOKING CONFIRMATION EMAIL
# ============================================================

def _send_booking_email(result: dict) -> None:
    """Send a confirmation email after a successful booking."""

    booking = result.get("booking_data")

    if not (result.get("booking_saved") and booking):
        return

    reference_id = booking.get("reference_id", "")

    try:

        send_visit_confirmation_email(
            reference_id=reference_id,
            name=booking.get("name", ""),
            phone=booking.get("phone", ""),
            address=booking.get("address", ""),
            details=booking.get("details", ""),
            date=booking.get("date", ""),
            time=booking.get("time", ""),
            comes_from=booking.get("comes_from", ""),
        )

        logger.info(
            "[run_agent] Booking confirmation email sent | ref=%s",
            reference_id,
        )

    except Exception:

        logger.exception(
            "[run_agent] Booking email failed | ref=%s",
            reference_id,
        )


# ============================================================
# INCOMING MESSAGE LOGGING
# ============================================================

def _log_incoming(
    message: IncomingMessage,
    client,
    history_rows,
) -> None:

    logger.info(
        "[run_agent] Incoming | sender_id=%s "
        "platform=%s page_id=%s text_len=%d history_turns=%d",
        message.sender_id,
        message.platform_name or str(message.platform_id),
        message.page_id,
        len(message.text or ""),
        len(history_rows or []),
    )

    if logger.isEnabledFor(logging.DEBUG):

        logger.debug(
            "[run_agent] Context | text=%s | summary=%s | "
            "last_bot_message=%s | history=\n%s",
            message.text or "(empty)",
            client.summary or "(none)",
            client.last_bot_message or "(none)",
            format_chat_history(history_rows or []) or "(none)",
        )


# ============================================================
# COMPLETED REQUEST LOGGING
# ============================================================

def _log_completed(
    message: IncomingMessage,
    result: dict,
    response_obj,
    usage: dict | None,
    booking_ref: str | None,
    duration: float = 0.0,
    ocr_result: dict | None = None,
) -> None:

    logger.info(
        "[run_agent] Completed | sender_id=%s "
        "intent=%s reply_len=%d has_booking_pdf=%s "
        "reference=%s tokens=%s cost_usd=%s",
        message.sender_id,
        result.get("intent"),
        len(response_obj.response or ""),
        bool(result.get("booking_pdf")),
        booking_ref or "None",

        usage.get("total_tokens", 0)
        if usage else "n/a",

        f"{usage.get('total_cost_usd', 0.0):.6f}"
        if usage else "n/a",
    )

    if usage and logger.isEnabledFor(logging.DEBUG):

        for node, node_usage in usage.get(
            "breakdown", {}
        ).items():

            logger.debug(
                "[run_agent] Usage | %-18s "
                "in=%d out=%d cost=$%.6f",
                node,
                node_usage.get("input", 0),
                node_usage.get("output", 0),
                node_usage.get("cost_usd", 0.0),
            )

        logger.debug(
            "[run_agent] Reply | %s",
            response_obj.response,
        )

    # --------------------------------------------------------
    # PRODUCTION SUMMARY
    # --------------------------------------------------------

    try:

        from utils.trace_logger import trace_logger

        trace_logger.log_production_summary(
            sender_id=message.sender_id,

            platform_name=(
                message.platform_name
                or str(message.platform_id)
            ),

            page_id=message.page_id,
            user_message=message.text or "",
            detected_intent=result.get("intent"),
            chat_summary=result.get("summary"),
            bot_response=response_obj.response,
            usage=usage,
            ocr_result=ocr_result,
            duration=duration,
        )

    except Exception as exc:

        logger.exception(
            "[run_agent] Production summary formatting failed: %s",
            exc,
        )