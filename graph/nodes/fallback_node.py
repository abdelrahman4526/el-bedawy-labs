import logging

from langchain_core.messages import HumanMessage, SystemMessage

from graph.prompts.fallback_prompt import FALLBACK_SYSTEM_PROMPT
from graph.state import AgentState
from graph.tools.handover_tool import build_handover_state

from llm.llm import get_gemini
from schemas.fallback import FallbackResponse

from utils.llm_utils import extract_token_usage


logger = logging.getLogger(__name__)


def fallback_node(state: AgentState) -> dict:
    """
    Handle explicit requests for human assistance.

    Flow:
        Get Context
        → Request Handover
        → Build Messages
        → Gemini Structured Output
        → Return State
    """

    # 1. Get conversation context
    user_message = state.get("user_message") or ""
    last_bot_message = state.get("last_bot_message") or ""
    sender_id = state.get("sender_id")

    logger.info(
        "[FALLBACK] Processing human handover | sender_id=%s",
        sender_id,
    )

    # 2. Request human handover
    handover_state = build_handover_state(state)

    # Default response is already available if the LLM fails.
    handover_state["fallback_usage"] = None

    # 3. Build messages
    context = f"""
====================
PREVIOUS BOT MESSAGE
====================
{last_bot_message or "None"}

====================
CURRENT USER MESSAGE
====================
{user_message}
"""

    messages = [
        SystemMessage(content=FALLBACK_SYSTEM_PROMPT),
        HumanMessage(content=context),
    ]

    # 4. Generate a natural handover response
    try:
        llm = get_gemini()

        structured_llm = llm.with_structured_output(
            FallbackResponse,
            include_raw=True,
        )

        result = structured_llm.invoke(messages)

        parsed = result.get("parsed")
        raw = result.get("raw")

        if raw is not None:
            handover_state["fallback_usage"] = (
                extract_token_usage(raw) or {}
            )

        if parsed is None:
            raise ValueError(
                "Gemini returned no parsed FallbackResponse"
            )

        reply = parsed.reply.strip()

        if not reply:
            raise ValueError(
                "Gemini returned an empty handover reply"
            )

        handover_state["response"] = reply
        handover_state["last_bot_message"] = reply

        logger.info(
            "[FALLBACK] Handover response generated | sender_id=%s",
            sender_id,
        )

    except Exception:
        logger.exception(
            "[FALLBACK] LLM failed; using default handover reply"
            " | sender_id=%s",
            sender_id,
        )

    # 5. Return handover state
    return handover_state