import logging
from datetime import datetime

from langchain_core.messages import HumanMessage, SystemMessage

from graph.prompts.booking_prompt import VISIT_SYSTEM_PROMPT
from graph.state import AgentState
from graph.tools.handover_tool import (
    HANDOVER_RULES,
    handover_tool,
    check_handover_call,
)
from graph.tools.visit_tool import save_visit_tool
from llm.llm import get_gemini
from schemas.booking import VisitReply
from services.messaging.client_services import ClientService
from services.domain.laboratory_service import LaboratoryService
from utils.history_utils import get_chat_history
from utils.llm_utils import extract_token_usage
from utils.text_utils import detect_language_fallback, get_platform_name
from utils.timeutils import now_local

logger = logging.getLogger(__name__)


def booking_node(state: AgentState) -> dict:
    """
    Handle home visit booking conversations.

    Flow:
        Get Context
        → Load Laboratory Info
        → Load Conversation History
        → Build Prompt
        → Gemini Tool Calling
        → Check Handover
        → Handle Booking
        → Return State
    """

    # ==================================================
    # 1. CONVERSATION CONTEXT
    # ==================================================

    page_id = state.get("page_id")
    sender_id = state.get("sender_id")
    platform_id = state.get("platform_id")
    branch_id = state.get("branch_id")

    user_message = state["user_message"]
    current_summary = state.get("summary") or ""
    last_bot_message = state.get("last_bot_message") or ""
    matched_context = state.get("rag_context") or ""

    # ==================================================
    # 2. LABORATORY INFORMATION
    # ==================================================

    lab_name, lab_location, lab_desc = (
        LaboratoryService.get_current_lab_info()
    )

    # ==================================================
    # 3. CONVERSATION HISTORY
    # ==================================================

    client_service = ClientService(
        platform_id=platform_id,
        page_id=page_id,
        sender_id=sender_id,
    )

    _, recent_history = get_chat_history(
        state,
        client_service,
    )

    # ==================================================
    # 4. BUILD SYSTEM PROMPT
    # ==================================================

    current_time = now_local().strftime("%Y-%m-%d %H:%M:%S %Z")

    system_prompt = f"""
{VISIT_SYSTEM_PROMPT}

{HANDOVER_RULES}

====================
BOOKING TOOL RULES
====================
- Call save_visit_tool only after collecting all required information
  and receiving explicit confirmation from the customer.
- Never invent missing patient information.
- Never invent a branch ID or platform name.
- The application automatically assigns the branch and platform.
- If the customer requests a human agent, call handover_tool only.

====================
LABORATORY INFORMATION
====================
Name: {lab_name}
Location: {lab_location}
Description: {lab_desc}

====================
CRITICAL: CURRENT TEMPORAL CONTEXT
====================
{current_time}

====================
RECENT CONVERSATION
====================
{recent_history}

====================
VERIFIED LAB INFORMATION
====================
{matched_context or "(No matching laboratory test found.)"}

====================
ALREADY COLLECTED SUMMARY
====================
Summary:
{current_summary}

Last bot message:
{last_bot_message}
"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    # ==================================================
    # 5. GEMINI TOOL CALLING
    # ==================================================

    try:
        llm = get_gemini().bind_tools(
            [
                handover_tool,
                save_visit_tool,
                VisitReply,
            ],
            tool_choice="any",
        )

        response = llm.invoke(messages)

        tokens = extract_token_usage(response) or {}

    except Exception:

        logger.exception(
            "[BOOKING] LLM error | sender_id=%s",
            sender_id,
        )

        fallback = detect_language_fallback(
            user_message,
            arabic=(
                "عذرًا، حدث خطأ مؤقت أثناء معالجة طلب حضرتك. "
                "حاول مرة أخرى بعد قليل."
            ),
            default=(
                "Sorry, a temporary error occurred. "
                "Please try again shortly."
            ),
        )

        return {
            "response": fallback,
            "summary": current_summary,
            "last_bot_message": fallback,
            "booking_saved": False,
            "booking_reference": None,
            "booking_pdf": None,
            "booking_data": None,
            "booking_usage": None,
        }

    # ==================================================
    # 6. CHECK HUMAN HANDOVER
    # ==================================================

    transfer = check_handover_call(
        response,
        state,
        "booking_usage",
        tokens,
    )

    if transfer is not None:
        return transfer

    # ==================================================
    # 7. CHECK TOOL CALLS
    # ==================================================

    if not response.tool_calls:

        reply = (
            response.content
            if isinstance(response.content, str)
            and response.content.strip()
            else "ممكن توضح طلبك أكتر؟"
        )

        return {
            "response": reply,
            "summary": current_summary,
            "last_bot_message": reply,
            "booking_saved": False,
            "booking_reference": None,
            "booking_pdf": None,
            "booking_data": None,
            "booking_usage": tokens,
        }

    tool_call = response.tool_calls[0]

    tool_name = tool_call.get("name")
    tool_args = dict(tool_call.get("args") or {})

    # ==================================================
    # 8. NORMAL CONVERSATION
    # ==================================================

    if tool_name == "VisitReply":

        reply = tool_args.get("reply") or "ممكن توضح طلبك أكتر؟"

        updated_summary = (
            tool_args.get("summary")
            or current_summary
        )

        return {
            "response": reply,
            "summary": updated_summary,
            "last_bot_message": reply,
            "booking_saved": False,
            "booking_reference": None,
            "booking_pdf": None,
            "booking_data": None,
            "booking_usage": tokens,
        }

    # ==================================================
    # 9. SAVE HOME VISIT
    # ==================================================

    if tool_name == "save_visit_tool":

        # Assign trusted application context.
        # Never use a branch or platform selected by the LLM.

        tool_args["comes_from"] = get_platform_name(
            platform_id
        )

        tool_args["branch_id"] = branch_id

        try:
            tool_result = save_visit_tool.invoke(
                tool_args
            )

        except Exception:

            logger.exception(
                "[BOOKING] Tool invocation failed | sender_id=%s",
                sender_id,
            )

            reply = detect_language_fallback(
                user_message,
                arabic="تعذر حفظ طلب الحجز، يرجى المحاولة مرة أخرى.",
                default="Unable to save your booking. Please try again.",
            )

            return {
                "response": reply,
                "summary": current_summary,
                "last_bot_message": reply,
                "booking_saved": False,
                "booking_reference": None,
                "booking_pdf": None,
                "booking_data": None,
                "booking_usage": tokens,
            }

        # ==================================================
        # BOOKING SAVED SUCCESSFULLY
        # ==================================================

        if tool_result.success:

            booking_reference = tool_result.reference_id

            booking_data = {
                "reference_id": booking_reference,
                "name": tool_args.get("name"),
                "age": tool_args.get("age"),
                "phone": tool_args.get("phone_number"),
                "address": tool_args.get("address"),
                "location_url": tool_args.get("location_url"),
                "details": tool_args.get("details"),
                "date": tool_args.get("date"),
                "time": tool_args.get("time"),
                "comes_from": tool_args["comes_from"],
                "branch_id": branch_id,
            }

            arabic_reply = (
                "تم استلام طلب حجزك بنجاح ✅\n\n"
                f"📌 رقم الطلب: {booking_reference}\n\n"
                "سيقوم فريق خدمة العملاء بالمعمل بالتواصل "
                "مع حضرتك قريبًا لتأكيد الموعد النهائي."
            )

            english_reply = (
                "Your booking request has been successfully received ✅\n\n"
                f"📌 Reference ID: {booking_reference}\n\n"
                "Our customer service team will contact you "
                "shortly to confirm the final appointment."
            )

            if tool_result.image_bytes:

                arabic_reply += (
                    "\n\nمرفق أدناه تذكرة الحجز الخاصة بحضرتك 🎫"
                )

                english_reply += (
                    "\n\nHere is your booking ticket 🎫"
                )

            reply = detect_language_fallback(
                user_message,
                arabic=arabic_reply,
                default=english_reply,
            )

            updated_summary = (
                f"{current_summary}\n\n"
                "--- BOOKING STATUS UPDATE ---\n"
                "Home visit request saved successfully.\n"
                f"Reference ID: {booking_reference}\n"
                f"Booked Tests: {tool_args.get('details')}\n"
                "Booking status: PENDING staff confirmation.\n"
                "Booking workflow: COMPLETED."
            ).strip()

            logger.info(
                "[BOOKING] Home visit saved | reference=%s branch_id=%s",
                booking_reference,
                branch_id,
            )

            return {
                "response": reply,
                "summary": updated_summary,
                "last_bot_message": reply,
                "booking_saved": True,
                "booking_reference": booking_reference,
                "booking_pdf": tool_result.image_bytes,
                "booking_data": booking_data,
                "booking_usage": tokens,
            }

        # ==================================================
        # BOOKING SAVE FAILED
        # ==================================================

        reply = detect_language_fallback(
            user_message,
            arabic=(
                tool_result.message
                or "حدث خطأ أثناء حفظ الحجز."
            ),
            default="An error occurred while saving your booking.",
        )

        return {
            "response": reply,
            "summary": current_summary,
            "last_bot_message": reply,
            "booking_saved": False,
            "booking_reference": None,
            "booking_pdf": None,
            "booking_data": None,
            "booking_usage": tokens,
        }

    # ==================================================
    # 10. UNEXPECTED TOOL CALL
    # ==================================================

    logger.warning(
        "[BOOKING] Unexpected tool call: %s",
        tool_name,
    )

    reply = detect_language_fallback(
        user_message,
        arabic="ممكن توضح طلبك أكتر؟",
        default="Could you please clarify your request?",
    )

    return {
        "response": reply,
        "summary": current_summary,
        "last_bot_message": reply,
        "booking_saved": False,
        "booking_reference": None,
        "booking_pdf": None,
        "booking_data": None,
        "booking_usage": tokens,
    }