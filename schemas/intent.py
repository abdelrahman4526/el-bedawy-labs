from enum import Enum
from typing import List

from pydantic import BaseModel, Field


class IntentType(str, Enum):
    VISIT = "visit"
    INQUIRY = "inquiry"
    COMPLAINT = "complaint"
    DIRECT = "direct"
    LABRESULTS = "labresults"
    FALLBACK = "fallback"


class RefinedQuery(BaseModel):

    query: str = Field(
        ...,
        min_length=1,
        description=(
            "The standardized English name of ONE distinct laboratory "
            "test or panel that best matches the user's intended request. "
            "Preserve medical specificity and distinguish individual tests "
            "from comprehensive panels. Do not include explanations."
        )
    )

    aliases: List[str] = Field(
        ...,
        min_length=1,
        description=(
            "Alternative names, medical abbreviations, common Arabic, "
            "Egyptian Arabic, and Franco-Arab terms referring to the same "
            "test. Include relevant terminology from the user's request. "
            "Exclude aliases belonging to related but different tests."
        )
    )

    keywords: List[str] = Field(
        ...,
        min_length=2,
        description=(
            "2-5 distinctive medical search terms that identify the exact "
            "test, including relevant English and Arabic terminology. "
            "Prioritize specific terms over broad medical categories "
            "that could match unrelated tests or panels."
        )
    )

    description: str = Field(
        ...,
        min_length=1,
        description=(
            "A short, medically accurate English description explaining "
            "what the test measures or estimates and its primary clinical "
            "purpose. Include distinguishing characteristics that separate "
            "it from similar tests. Avoid unrelated medical information."
        )
    )

class IntentResponse(BaseModel):

    intent: IntentType = Field(
        ...,
        description="The main intent classification of the user's message."
    )

    refined_queries: List[RefinedQuery] = Field(
        ...,
        description="One RefinedQuery per requested lab test/panel. Empty list [] for fallback or if no lab retrieval is needed. The key must always be included."
    )
