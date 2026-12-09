import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage

from graph.prompts.direct_prompt import DIRECT_SYSTEM_PROMPT
from graph.state import AgentState
from graph.tools.handover_tool import (
    handover_tool,
    check_handover_call,
    parse_reply_tool,
)
from llm.llm import get_gemini
from schemas.direct import DirectResponse
from services.messaging.client_services import ClientService
from services.domain.laboratory_service import LaboratoryService
from utils.history_utils import get_chat_history
from utils.llm_utils import extract_token_usage


logger = logging.getLogger(__name__)


def direct_node(state: AgentState) -> dict:
    """
    Handle direct/general conversational messages.

    Flow:
        Get Context
        → Load Laboratory and Branch Information
        → Load History
        → Build Prompt
        → Structured Gemini
        → Return State
    """

    # 1. Get conversation context

    user_message = state.get("user_message") or ""
    current_summary = state.get("summary") or ""
    last_bot_message = state.get("last_bot_message") or ""

    platform_id = state.get("platform_id")
    page_id = state.get("page_id")
    sender_id = state.get("sender_id")

    try:

        # 2. Load laboratory and branch information

        lab_context = LaboratoryService.get_lab_context(
            platform_id=platform_id,
            page_id=page_id,
        )

        lab_information = json.dumps(
            lab_context,
            ensure_ascii=False,
            indent=2,
        )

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
            "[DIRECT] Processing message | "
            "history=%d | branches=%d",
            len(history),
            len(lab_context["branches"]),
        )

        # 4. Build system prompt

        system_prompt = f"""
{DIRECT_SYSTEM_PROMPT}

====================================================
LABORATORY & BRANCH INFORMATION
====================================================

{lab_information}

====================================================
MEMORY & CONTEXT
====================================================

Summary:
{current_summary or "None"}

Last Bot Message:
{last_bot_message or "None"}

Recent History:
{recent_history or "None"}
"""

        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_message),
        ]

        # 5. Generate structured response

        llm = get_gemini().bind_tools(
            [handover_tool, DirectResponse],
            tool_choice="any",
        )

        response = llm.invoke(messages)

        tokens = extract_token_usage(response) or {}

        # 6. Check human handover

        transfer = check_handover_call(
            response,
            state,
            "direct_usage",
            tokens,
        )

        if transfer is not None:
            return transfer

        # 7. Parse response

        parsed = parse_reply_tool(
            response,
            DirectResponse,
        )

        # 8. Return updated graph state

        return {
            "response": parsed.reply,
            "summary": parsed.summary,
            "last_bot_message": parsed.reply,
            "direct_usage": tokens,
        }

    except Exception as exc:

        logger.exception(
            "[DIRECT] Failed to generate response: %s",
            exc,
        )

        fallback = (
            "عذراً، حدث خطأ مؤقت أثناء معالجة رسالتك. "
            "يرجى المحاولة مرة أخرى."
        )

        return {
            "response": fallback,
            "summary": current_summary,
            "last_bot_message": fallback,
            "direct_usage": None,
        }