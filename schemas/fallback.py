from pydantic import BaseModel, Field


class FallbackResponse(BaseModel):

    reply: str = Field(
        ...,
        min_length=1,
        description=(
            "A concise and natural response acknowledging "
            "the customer's request for human handover."
        ),
    )