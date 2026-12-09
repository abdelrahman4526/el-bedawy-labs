import logging

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from graph.state import AgentState
from graph.prompts.result_prompt import (
    LABRESULTS_SYSTEM_PROMPT,
    RESULT_ACCESS_TEXT,
)

from utils.history_utils import format_chat_history
from utils.llm_utils import extract_token_usage

from llm.llm import get_gemini


logger = logging.getLogger(__name__)


class LabResultsResponse(BaseModel):

    acknowledgement: str = Field(
        description=(
            "A short contextual acknowledgement in the "
            "customer's language. Empty when no additional "
            "acknowledgement is necessary."
        )
    )

    summary: str = Field(
        description=(
            "Updated cumulative English conversation summary "
            "preserving relevant previous information and "
            "the current laboratory result inquiry."
        )
    )


def result_node(state: AgentState) -> dict:

    # 1. Get conversation context

    user_message = state.get("user_message") or ""
    current_summary = state.get("summary") or ""
    last_bot_message = state.get("last_bot_message") or ""

    chat_history = format_chat_history(
        state.get("chat_history") or []
    )

    acknowledgement = ""
    updated_summary = current_summary
    labresults_usage = None

    # 2. Build system prompt

    system_prompt = f"""
{LABRESULTS_SYSTEM_PROMPT}

====================================================
MEMORY
====================================================

Summary:
{current_summary or "(No summary)"}

Last Bot Message:
{last_bot_message or "(No previous response)"}

====================================================
RECENT CHAT HISTORY
====================================================

{chat_history or "(No previous chat history)"}
"""

    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_message),
    ]

    # 3. LLM structured output

    try:

        llm = get_gemini().with_structured_output(
            LabResultsResponse,
            include_raw=True,
        )

        result = llm.invoke(messages)

        raw = result.get("raw")
        parsed = result.get("parsed")

        if raw is not None:
            labresults_usage = extract_token_usage(raw) or {}

        if parsed is None:
            raise ValueError(
                "No structured LabResultsResponse returned"
            )

        acknowledgement = parsed.acknowledgement.strip()

        updated_summary = (
            parsed.summary.strip() or current_summary
        )

    except Exception:

        logger.exception(
            "[LABRESULTS] LLM processing failed"
        )

        updated_summary = (
            f"{current_summary}\n"
            "Customer asked about laboratory results."
        ).strip()

    # 4. Build final customer response

    if acknowledgement:

        final_reply = (
            f"{acknowledgement}\n\n"
            f"{RESULT_ACCESS_TEXT}"
        )

    else:

        final_reply = RESULT_ACCESS_TEXT

    # 5. Update summary

    updated_summary = (
        f"{updated_summary}\n"
        "Human handover requested for result assistance."
    ).strip()

    # 6. Request human handover

    logger.info(
        "[LABRESULTS] Result instructions prepared | "
        "sender_id=%s | handover_requested=True",
        state.get("sender_id"),
    )

    # 7. Return state

    return {
        "response": final_reply,
        "summary": updated_summary,
        "last_bot_message": final_reply,
        "labresults_saved": False,
        "labresults_usage": labresults_usage,
        "handover_requested": True,
    }