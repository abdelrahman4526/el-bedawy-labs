from typing import Any, Optional, TypedDict

from schemas.intent import IntentType, RefinedQuery


class AgentState(TypedDict, total=False):

    # ==================================================
    # PLATFORM
    # ==================================================

    page_id: Optional[str]
    sender_id: Optional[str]
    platform_id: Optional[int]
    platform_name: Optional[str]
    laboratory_id: Optional[int]
    branch_id: Optional[int]   

    # ==================================================
    # CONVERSATION
    # ==================================================

    user_message: str
    response: Optional[str]
    chat_history: Optional[list[dict[str, Any]]]
    summary: Optional[str]
    last_bot_message: Optional[str]

    # ==================================================
    # ROUTING
    # ==================================================

    intent: Optional[IntentType]
    

    # ==================================================
    # RAG
    # ==================================================

    refined_queries: Optional[list[RefinedQuery]]
    rag_context: Optional[str]

    # ==================================================
    # BOOKING
    # ==================================================

    booking_data: Optional[dict[str, Any]]
    booking_reference: Optional[str]
    visit_reference: Optional[str]
    booking_pdf: Optional[bytes]
    booking_saved: Optional[bool]

    # ==================================================
    # COMPLAINT
    # ==================================================

    complaint_saved: Optional[bool]

    # ==================================================
    # INQUIRY
    # ==================================================

    inquiry_saved: Optional[bool]

    # ==================================================
    # FALLBACK / HANDOVER
    # ==================================================

    handover_requested: Optional[bool]

    # ==================================================
    # USAGE
    # ==================================================

    intent_usage: Optional[dict[str, Any]]
    retrieval_usage: Optional[dict[str, Any]]
    lab_info_usage: Optional[dict[str, Any]]
    booking_usage: Optional[dict[str, Any]]
    complaint_usage: Optional[dict[str, Any]]
    inquiry_usage: Optional[dict[str, Any]]
    direct_usage: Optional[dict[str, Any]]