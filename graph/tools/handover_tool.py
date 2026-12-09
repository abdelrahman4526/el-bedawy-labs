import logging

from langchain_core.tools import tool

from utils.text_utils import detect_language_fallback


logger = logging.getLogger(__name__)

HANDOVER_RULES = ""


@tool
def handover_tool() -> dict:
    """Request human handover for the current conversation."""

    return {
        "handover_requested": True,
    }


def build_handover_state(
    state,
    usage_key=None,
    usage=None,
) -> dict:

    current_summary = state.get("summary") or ""

    reply = detect_language_fallback(
        state.get("user_message") or "",
        arabic="حاضر يا فندم، هحوّل حضرتك لخدمة العملاء.",
        default="I'll transfer you to our customer service team.",
    )

    handover_summary = "Customer requested human handover."

    if handover_summary not in current_summary:
        current_summary = (
            f"{current_summary}\n{handover_summary}"
        ).strip()

    updates = {
        **handover_tool.invoke({}),
        "intent": "fallback",
        "response": reply,
        "summary": current_summary,
        "last_bot_message": reply,
    }

    if usage_key:
        updates[usage_key] = usage

    logger.info(
        "[HANDOVER] Transfer requested | "
        "platform_id=%s page_id=%s sender_id=%s",
        state.get("platform_id"),
        state.get("page_id"),
        state.get("sender_id"),
    )

    return updates


def check_handover_call(
    response,
    state,
    usage_key,
    usage,
):

    for call in getattr(response, "tool_calls", None) or []:

        if call.get("name") == handover_tool.name:

            return build_handover_state(
                state=state,
                usage_key=usage_key,
                usage=usage,
            )

    return None


def parse_reply_tool(response, schema):

    for call in getattr(response, "tool_calls", None) or []:

        if call.get("name") == schema.__name__:

            return schema.model_validate(
                call.get("args") or {}
            )

    raise ValueError(
        f"No {schema.__name__} tool call returned"
    )