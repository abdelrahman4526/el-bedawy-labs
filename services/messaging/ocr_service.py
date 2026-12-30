import logging
import mimetypes
import os
import time
from typing import Optional, Union

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from config import Config
from utils.trace_logger import trace_logger

logger = logging.getLogger(__name__)


# ── Pydantic Schemas ──────────────────────────────────────────────────────────

from typing import Optional

from pydantic import BaseModel, Field


class TestItem(BaseModel):

    name: str = Field(
        description="Test name as written, e.g. CBC, FBS, TSH"
    )

    confidence: float = Field(
        ge=0.0,
        le=1.0,
        description="Legibility of this specific entry (0.0 to 1.0)",
    )


class OfferItem(BaseModel):

    name: str = Field(
        description="Offer/bundle title exactly as written, e.g. 'باقة اطمئن'"
    )

    price: Optional[str] = Field(
        description=(
            "Price exactly as written including currency, "
            "e.g. '499 جنيه'; null if no price is visible"
        )
    )


class PrescriptionOCRResult(BaseModel):

    is_result_receipt: bool = Field(
        description=(
            "True for a laboratory receipt or collection slip "
            "for accessing results of an existing visit, "
            "not a new test order."
        )
    )

    is_prescription: bool = Field(
        description=(
            "True if image is a medical prescription, doctor's order, "
            "lab request form, OR a lab offer/package/bundle flyer. "
            "False for result receipts and unrelated images."
        )
    )

    is_offer_or_bundle: bool = Field(
        description=(
            "True only if the image is a promotional lab offer, "
            "package, bundle, or discounted test menu. "
            "Always false for prescriptions and request forms."
        )
    )

    offers: list[OfferItem] = Field(
        description=(
            "Offers/bundles shown on the flyer (name + price only); "
            "empty if not an offer."
        )
    )

    extracted_text: str = Field(
        description=(
            "Visible text as written; [illegible] for unreadable parts; "
            "empty if unrelated."
        )
    )

    tests: list[TestItem] = Field(
        description=(
            "Requested tests for prescriptions only. "
            "MUST be empty for offers/bundles and unrelated images."
        )
    )
# ── Internal Helpers ──────────────────────────────────────────────────────────

def _detect_mime_type(image_bytes: bytes, file_path: str = None) -> str:
    """Detect image MIME type from magic header bytes or file extension."""
    if image_bytes.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if image_bytes.startswith(b"\x89PNG"):
        return "image/png"
    if image_bytes.startswith(b"RIFF") and b"WEBP" in image_bytes[:16]:
        return "image/webp"
    if file_path:
        guessed_type, _ = mimetypes.guess_type(file_path)
        if guessed_type:
            return guessed_type
    return "image/jpeg"


_shared_genai_client = None


def _get_genai_client() -> genai.Client:
    """Retrieve or instantiate a shared Google GenAI Client singleton."""
    global _shared_genai_client
    if _shared_genai_client is None:
        api_key = Config.GEMINI_API_KEY
        if not api_key:
            raise ValueError("GEMINI_API_KEY must be set in configuration.")
        _shared_genai_client = genai.Client(api_key=api_key)
    return _shared_genai_client


# ── Layer 1 Public Interface ─────────────────────────────────────────────────
OCR_SYSTEM_PROMPT = """
You are a specialized medical OCR assistant.

Your task is to understand medical documents and accurately
extract the investigations requested by the doctor.

Instructions:

1. Identify the document type.

   A laboratory result receipt belongs to an existing visit
   and may contain payment details, result collection dates,
   QR codes or result access instructions.

   For result receipts, return is_result_receipt=true,
   is_prescription=false, is_offer_or_bundle=false,
   extracted_text="", tests=[], offers=[].
   Never extract access credentials.

2. For prescriptions, doctor's orders and laboratory request
   forms, set is_prescription=true.

3. Understand how the doctor indicates requested investigations.
   For printed checklists, distinguish printed test options
   from the doctor's handwritten selections.

   Interpret marks according to the overall marking pattern.
   A line crossing a test may indicate selection or cancellation
   depending on its visual context.

4. Extract all requested investigations exactly as written.
   Preserve original medical names and abbreviations.
   Never add unrequested or medically related tests.

5. Transcribe relevant medical text into extracted_text.
   Ignore patient information, doctor information, medications,
   branding and unrelated content.

6. Evaluate the accuracy and completeness of the entire
   prescription before assigning confidence.

   If any requested investigation remains uncertain, unreadable,
   potentially missing or incorrectly selected, assign confidence
   below 0.85 to all extracted tests.

7. For promotional offers, set is_prescription=true and
   is_offer_or_bundle=true. Extract exact offer names and
   visible prices, with tests=[].

8. For unrelated images and actual laboratory result reports,
   return all flags as false and empty extraction fields.

Return only structured data using the existing schema.
"""

def analyze_prescription_image(
    image_path_or_bytes: Union[str, bytes, os.PathLike],
) -> tuple[PrescriptionOCRResult, dict[str, int]]:
    """
    Layer 1 OCR: Takes an image path or raw bytes, sends it to Gemini multimodally,
    and returns a validated PrescriptionOCRResult along with token usage.

    Zero database operations, zero business logic, zero threshold evaluation.
    """
    file_path = None
    if isinstance(image_path_or_bytes, (str, os.PathLike)):
        file_path = str(image_path_or_bytes)
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"Prescription image not found at: {file_path}")
        with open(file_path, "rb") as f:
            image_bytes = f.read()
    elif isinstance(image_path_or_bytes, (bytes, bytearray)):
        image_bytes = bytes(image_path_or_bytes)
    else:
        raise TypeError(f"Expected str, PathLike, or bytes, got {type(image_path_or_bytes)}")

    if not image_bytes:
        raise ValueError("Prescription image content is empty.")

    mime_type = _detect_mime_type(image_bytes, file_path)
    client = _get_genai_client()
    model_name = Config.OCR_MODEl

    image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)

    logger.info(
        "🔬 [OCR] Calling Gemini model=%s | mime_type=%s | bytes_len=%d",
        model_name, mime_type, len(image_bytes),
    )

    trace_logger.start_pipeline("OCR PIPELINE")
    try:
        trace_logger.step(
            "Gemini Multimodal OCR Call",
            input_data={
                "model": model_name,
                "mime_type": mime_type,
                "image_bytes_len": len(image_bytes),
                "source": file_path or "bytes",
            },
        )

        ocr_start = time.time()
        response = client.models.generate_content(
            model=model_name,
            contents=[image_part, "Extract the data from this image."],
            config=types.GenerateContentConfig(
                system_instruction=OCR_SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=PrescriptionOCRResult,
                temperature=0.0,
            ),
        )
        ocr_duration = time.time() - ocr_start

        ocr_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            ocr_usage["input_tokens"] = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            ocr_usage["output_tokens"] = getattr(response.usage_metadata, "candidates_token_count", 0) or 0
            ocr_usage["total_tokens"] = getattr(response.usage_metadata, "total_token_count", 0) or 0

        if hasattr(response, "parsed") and isinstance(response.parsed, PrescriptionOCRResult):
            result = response.parsed
        elif response.text:
            result = PrescriptionOCRResult.model_validate_json(response.text)
        else:
            raise ValueError("Gemini returned an empty response for prescription OCR.")

        if result.is_result_receipt:
            result = result.model_copy(update={
                "is_prescription": False, "is_offer_or_bundle": False,
                "extracted_text": "", "tests": [], "offers": [],
            })
        logger.info("[OCR] is_result_receipt=%s", result.is_result_receipt)

        logger.info(
            "🔬 [OCR] Completed: is_prescription=%s | is_offer=%s | offers_count=%d | tests_count=%d | total_tokens=%d",
            result.is_prescription, result.is_offer_or_bundle, len(result.offers),
            len(result.tests), ocr_usage["total_tokens"],
        )

        trace_logger.log_llm_call(
            model=model_name,
            duration=ocr_duration,
            input_tokens=ocr_usage["input_tokens"],
            output_tokens=ocr_usage["output_tokens"],
            call_type="ocr_multimodal",
        )
        trace_logger.log_output({
            "is_prescription": result.is_prescription,
            "is_offer_or_bundle": result.is_offer_or_bundle,
            "offers": [f"{o.name} - {o.price}" for o in result.offers],
            "tests_found": len(result.tests),
            "tests": [f"{t.name} ({t.confidence:.2f})" for t in result.tests],
            "total_tokens": ocr_usage["total_tokens"],
        })
        logger.debug(
            "[OCR FULL TRANSCRIPTION]\n%s\n[END OCR TRANSCRIPTION]",
            result.extracted_text
        )
        return result, ocr_usage
    finally:
        trace_logger.end_pipeline("OCR PIPELINE")