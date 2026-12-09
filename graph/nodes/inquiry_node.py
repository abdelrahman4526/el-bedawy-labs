import logging

from langchain_core.messages import HumanMessage, SystemMessage

from graph.prompts.inquiry_prompt import INQUIRY_SYSTEM_PROMPT
from graph.state import AgentState
from graph.tools.handover_tool import (
    HANDOVER_RULES, handover_tool, check_handover_call, parse_reply_tool,
)
from llm.llm import get_gemini
from schemas.inquiry import InquiryResponse
from services.messaging.client_services import ClientService
from services.domain.laboratory_service import LaboratoryService
from utils.history_utils import get_chat_history
from utils.llm_utils import extract_token_usage

logger = logging.getLogger(__name__)



def inquiry_node(state: AgentState) -> dict:
    """
    Handle laboratory inquiry messages using RAG context.

    Flow:
        Get Context
        → Load Lab Info from DB
        → Load History + RAG
        → Build Prompt
        → Structured Gemini
        → Return State
    """

    # 1. Get conversation context
    user_message = state.get("user_message", "")
    current_summary = state.get("summary") or ""
    last_bot_message = state.get("last_bot_message") or ""
    rag_context = state.get("rag_context") or ""


    platform_id = state.get("platform_id")
    page_id = state.get("page_id")
    sender_id = state.get("sender_id")

    # 2. Fetch dynamic Lab Info from DB
    lab_name, lab_location, lab_desc = LaboratoryService.get_current_lab_info()

    # 3. Load recent conversation history
    client_service = ClientService(
        platform_id=platform_id,
        page_id=page_id,
        sender_id=sender_id,
    )

    history, recent_history = get_chat_history(
        state,
        client_service,
    )

    logger.info(
        "[INQUIRY] Processing message | history=%d | has_rag=%s",
        len(history),
        bool(rag_context),
    )

    # 4. Build the LLM prompt with dynamic Lab details
    system_prompt = f"""
{INQUIRY_SYSTEM_PROMPT}

{HANDOVER_RULES}

====================
LABORATORY INFORMATION
====================
Name: {lab_name}
Location: {lab_location}
Description: {lab_desc}

====================
RETRIEVED KNOWLEDGE
====================
{rag_context or "(No laboratory information retrieved.)"}

====================
MEMORY & CONTEXT
====================
Summary: {current_summary or "None"}

Last Bot Message: {last_bot_message or "None"}

Recent History:
{recent_history or "None"}
"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    # 5. Generate structured inquiry response
    try:
        llm = get_gemini().bind_tools(
            [handover_tool, InquiryResponse],
            tool_choice="any",
        )
        response = llm.invoke(messages)
        tokens = extract_token_usage(response) or {}

        transfer = check_handover_call(response, state, "inquiry_usage", tokens)
        if transfer is not None:
            return transfer

        parsed = parse_reply_tool(response, InquiryResponse)

        # 6. Return updated graph state
        return {
            "response": parsed.reply,
            "summary": parsed.summary,
            "last_bot_message": parsed.reply,
            "inquiry_usage": tokens,
        }

    except Exception as exc:
        logger.exception(
            "[INQUIRY] Failed to generate response: %s",
            exc,
        )

        fallback = (
            "عذراً، حدث خطأ مؤقت أثناء معالجة الاستفسار. "
            "يرجى المحاولة مرة أخرى."
        )

        return {
            "response": fallback,
            "summary": current_summary,
            "last_bot_message": fallback,
            "inquiry_usage": None,
        }