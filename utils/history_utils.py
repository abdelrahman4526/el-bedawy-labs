import logging

from datetime import datetime
from typing import Any


logger = logging.getLogger(__name__)


def get_chat_history(
    state,
    client_service,
    limit: int = 6,
) -> tuple[list[dict[str, Any]], str]:
    """Get chat history from state or client service and format it."""

    if limit <= 0:
        return [], ""

    history = state.get("chat_history")

    if history is None:
        try:
            history = client_service.get_chat_history(limit=limit)

        except Exception:
            logger.exception("Failed to load chat history")
            history = []

    history = (history or [])[-limit:]

    return history, format_chat_history(history)


def format_chat_history(
    history_exchanges: list[dict[str, Any]],
) -> str:
    """Format customer, AI and human agent exchanges for the LLM."""

    if not history_exchanges:
        return ""

    history_lines = []

    for turn in history_exchanges:

        user_message = turn.get("user") or ""
        bot_message = turn.get("bot") or ""
        sender_type = turn.get("sender_type") or "ai"

        timestamp = turn.get("timestamp")
        time_prefix = ""

        if timestamp:
            try:
                dt = datetime.fromisoformat(timestamp)

                formatted_timestamp = dt.strftime(
                    "%Y-%m-%d %H:%M"
                )

                time_prefix = f"[{formatted_timestamp}] "

            except (ValueError, TypeError):
                pass

        responder = (
            "Human Agent"
            if sender_type == "human"
            else "Bot"
        )

        exchange_lines = []

        if user_message:
            exchange_lines.append(
                f"{time_prefix}User: {user_message}"
            )

        if bot_message:
            exchange_lines.append(
                f"{time_prefix}{responder}: {bot_message}"
            )

        if exchange_lines:
            history_lines.append(
                "\n".join(exchange_lines)
            )

    return "\n---\n".join(history_lines)