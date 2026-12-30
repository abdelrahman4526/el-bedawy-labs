import logging
import time

from graph.graph import get_agent_graph
from graph.response import AgentResponse
from notification_center import (
    send_production_alert,
    send_visit_confirmation_email,
)
from schemas.incoming_message import IncomingMessage
from services.messaging.client_services import ClientService
from services.domain.page_service import PageService
from services.shared.subscription_service import SubscriptionService
from services.shared.subscription_consumer import consume_subscription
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


def run_agent(
    message: IncomingMessage,
    ocr_usage: dict | None = None,
    laboratory_id: int | None = None,
    *,
    include_handover: bool = False,
    image_count: int = 0,
    forced_intent: str | None = None,
) -> (
    tuple[str | None, bytes | None, str | None]
    | tuple[str | None, bytes | None, str | None, bool]
):
    """
    Run the agent graph and return its response.

    Legacy:
        (reply, pdf, reference)

    Handover support:
        (reply, pdf, reference, handover_requested)
    """

    def output(
        reply,
        pdf=None,
        reference=None,
        handover=False,
    ):
        if include_handover:
            return reply, pdf, reference, handover

        if handover:
            raise RuntimeError(
                "Handover requires run_agent("
                "include_handover=True)"
            )

        return reply, pdf, reference

    t_start = time.perf_counter()
    t0 = time.perf_counter()

    # ==================================================
    # PAGE AND LABORATORY LOOKUP
    # ==================================================

    page = PageService.get_page_by_page_and_platform(
        page_id=message.page_id,
        platform_id=message.platform_id,
    )

    if not page:
        logger.warning(
            "[run_agent] Page not found | "
            "page_id=%s platform_id=%s",
            message.page_id,
            message.platform_id,
        )

        return output(None)

    if (
        laboratory_id is not None
        and laboratory_id != page.laboratory_id
    ):
        logger.error(
            "[run_agent] Laboratory mismatch | page_id=%s",
            message.page_id,
        )

        return output(None)

    laboratory_id = page.laboratory_id
    branch_id = page.branch_id

    # ==================================================
    # CLIENT LOOKUP
    # ==================================================

    client_service = ClientService(
        platform_id=message.platform_id,
        page_id=message.page_id,
        sender_id=message.sender_id,
    )

    client = client_service.get_or_create_client()

    # ==================================================
    # HANDOVER CHECK
    # ==================================================

    if client_service.is_handover():

        logger.info(
            "[run_agent] AI skipped | handover active | "
            "sender_id=%s page_id=%s platform_id=%s",
            message.sender_id,
            message.page_id,
            message.platform_id,
        )

        return output(None)

    lookup_duration = time.perf_counter() - t0

    RequestProfiler.record_stage(
        "client_lookup",
        lookup_duration,
    )

    RequestProfiler.record_external(
        "mysql_client_lookup",
        lookup_duration,
    )

    # ==================================================
    # LOAD CHAT HISTORY
    # ==================================================

    t0 = time.perf_counter()

    history_rows = client_service.get_chat_history(
        limit=8
    )

    RequestProfiler.record_stage(
        "chat_history_load",
        time.perf_counter() - t0,
    )

    _log_incoming(
        message,
        client,
        history_rows,
    )

    # ==================================================
    # BUILD AGENT STATE
    # ==================================================

    state = _build_state(
        message=message,
        client=client,
        laboratory_id=laboratory_id,
        branch_id=branch_id,
        history_rows=history_rows,
    )

    # ==================================================
    # RUN AGENT GRAPH
    # ==================================================

    try:

        if forced_intent is not None:
            if forced_intent != "labresults":
                raise ValueError("Unsupported forced intent")
            state["forced_intent"] = forced_intent
            state["intent"] = forced_intent
        result = get_agent_graph().invoke(state)

        response_obj = AgentResponse.from_result(
            result
        )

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

        return output(FALLBACK_REPLY)

    # ==================================================
    # HANDOVER REQUEST
    # ==================================================

    handover_requested = (
        result.get("handover_requested") is True
    )

    # ==================================================
    # USAGE TRACKING
    # ==================================================

    t0 = time.perf_counter()

    usage = _record_usage(
        message,
        result,
        ocr_usage,
    )

    # OCR and text units were billed during preparation. Only a multi-image
    # agent batch incurs one additional unit. Model cost is independent.
    try:
        if image_count > 1:
            if not consume_subscription(message, count=1):
                logger.error("[BILLING] Multi-image surcharge failed")
        llm_usage = calc_total_usage(result, ocr_usage=None)
        cost = llm_usage.get("total_cost_usd", 0.0)
        if cost:
            subscription = SubscriptionService.get_subscription_by_laboratory_id(laboratory_id)
            if not SubscriptionService.record_cost(subscription, cost):
                logger.error("[BILLING] LLM cost recording failed")
    except Exception:
        logger.exception("[BILLING] Agent billing failed")

    # ==================================================
    # SAVE AI MEMORY
    # ==================================================

    if not handover_requested:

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

    # ==================================================
    # BOOKING EMAIL
    # ==================================================

    if not handover_requested:
        _send_booking_email(result)

    booking_ref = (
        result.get("booking_reference")
        or result.get("visit_reference")
    )

    # ==================================================
    # LOG COMPLETED REQUEST
    # ==================================================

    _log_completed(
        message=message,
        result=result,
        response_obj=response_obj,
        usage=usage,
        booking_ref=booking_ref,
        duration=time.perf_counter() - t_start,
    )

    # ==================================================
    # RETURN HANDOVER RESPONSE
    # ==================================================

    if handover_requested:

        logger.info(
            "[run_agent] Handover requested | "
            "sender_id=%s page_id=%s",
            message.sender_id,
            message.page_id,
        )

        return output(
            response_obj.response,
            handover=True,
        )

    # ==================================================
    # RETURN NORMAL RESPONSE
    # ==================================================

    return output(
        response_obj.response,
        result.get("booking_pdf"),
        booking_ref,
    )


# ==================================================
# BUILD AGENT STATE
# ==================================================

def _build_state(
    message: IncomingMessage,
    client,
    laboratory_id,
    branch_id,
    history_rows,
) -> dict:

    return {
        # Platform
        "page_id": message.page_id,
        "sender_id": message.sender_id,
        "platform_id": message.platform_id,

        "platform_name": (
            message.platform_name
            or str(message.platform_id)
        ),

        # Laboratory
        "laboratory_id": laboratory_id,
        "branch_id": branch_id,

        # Conversation
        "user_message": message.text or "",
        "summary": client.summary or "",

        "last_bot_message": (
            client.last_bot_message or ""
        ),

        "chat_history": history_rows or [],

        # Routing
        "intent": None,
        "response": None,

        # Handover
        "handover_requested": False,

        # RAG
        "refined_queries": [],
        "rag_context": None,

        # Usage
        "intent_usage": None,
        "retrieval_usage": None,
        "lab_info_usage": None,
        "booking_usage": None,
        "complaint_usage": None,
        "direct_usage": None,
        "inquiry_usage": None,
        "labresults_usage": None,

        # Booking
        "booking_reference": None,
        "booking_saved": None,
        "booking_data": None,

        # Complaint
        "complaint_saved": None,

        # Inquiry
        "inquiry_saved": None,
    }


# ==================================================
# RECORD USAGE
# ==================================================

def _record_usage(
    message: IncomingMessage,
    result: dict,
    ocr_usage: dict | None,
) -> dict | None:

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
            "[run_agent] Usage calculation failed"
        )

        return None


# ==================================================
# SAVE CHAT EXCHANGE
# ==================================================

def _save_exchange(
    client_service,
    client,
    message,
    result,
    response_obj,
) -> None:

    try:

        client_service.save_chat_exchange(
            user_message=message.text or "",
            bot_reply=response_obj.response,

            summary=(
                result.get("summary")
                or client.summary
            ),

            sender_type="ai",
        )

    except Exception:

        logger.exception(
            "[run_agent] save_chat_exchange failed"
        )


# ==================================================
# BOOKING CONFIRMATION EMAIL
# ==================================================

def _send_booking_email(result: dict) -> None:

    booking = result.get("booking_data")

    if not (
        result.get("booking_saved")
        and booking
    ):
        return

    reference_id = booking.get(
        "reference_id", ""
    )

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
            "[run_agent] Booking confirmation email sent | "
            "ref=%s",
            reference_id,
        )

    except Exception:

        logger.exception(
            "[run_agent] Booking email failed | ref=%s",
            reference_id,
        )


# ==================================================
# LOG INCOMING MESSAGE
# ==================================================

def _log_incoming(
    message: IncomingMessage,
    client,
    history_rows,
) -> None:

    logger.info(
        "[run_agent] Incoming | "
        "sender_id=%s platform=%s page_id=%s "
        "text_len=%d history_turns=%d",
        message.sender_id,
        message.platform_name or str(message.platform_id),
        message.page_id,
        len(message.text or ""),
        len(history_rows or []),
    )

    if logger.isEnabledFor(logging.DEBUG):

        logger.debug(
            "[run_agent] Context | "
            "text=%s | summary=%s | "
            "last_bot_message=%s | history=\n%s",
            message.text or "(empty)",
            client.summary or "(none)",
            client.last_bot_message or "(none)",
            format_chat_history(history_rows or []) or "(none)",
        )


# ==================================================
# LOG COMPLETED REQUEST
# ==================================================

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
        "[run_agent] Completed | "
        "sender_id=%s intent=%s reply_len=%d "
        "has_booking_pdf=%s reference=%s "
        "handover=%s tokens=%s cost_usd=%s",

        message.sender_id,
        result.get("intent"),
        len(response_obj.response or ""),
        bool(result.get("booking_pdf")),
        booking_ref or "None",
        result.get("handover_requested", False),

        usage.get("total_tokens", 0)
        if usage else "n/a",

        f"{usage.get('total_cost_usd', 0.0):.6f}"
        if usage else "n/a",
    )

    if usage and logger.isEnabledFor(logging.DEBUG):

        for node, u in usage.get(
            "breakdown", {}
        ).items():

            logger.debug(
                "[run_agent] Usage | %-18s "
                "in=%d out=%d cost=$%.6f",
                node,
                u.get("input", 0),
                u.get("output", 0),
                u.get("cost_usd", 0.0),
            )

        logger.debug(
            "[run_agent] Reply | %s",
            response_obj.response,
        )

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

    except Exception:

        logger.exception(
            "[run_agent] Production summary formatting failed"
        )