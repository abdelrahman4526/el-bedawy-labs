from pydantic import BaseModel, Field


class VisitReply(BaseModel):
    """
    Structured conversational output for the home visit booking node.
    """

    reply: str = Field(
        ...,
        description=(
            "The natural language reply to send back to the patient. "
            "Egyptian Arabic by default, matching the patient's language. "
            "Ask for missing required booking fields one at a time. "
            "When requesting the written address, politely mention that "
            "the customer may optionally send a Google Maps location link. "
            "Never require a location link or repeatedly ask for it. "
            "Never invent or assume missing booking data."
        ),
    )

    summary: str = Field(
        ...,
        description=(
            "The updated cumulative booking summary. "
            "Preserve all previously known patient and booking information. "
            "Preserve the exact location_url if provided by the customer. "
            "If no location URL was provided, treat it as optional and missing. "
            "Apply any new updates and never invent missing values. "
            "Follow the SUMMARY GUIDELINES section of the system prompt."
        ),
    )