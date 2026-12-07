import io
import json
import logging
from urllib.parse import urlparse
from flask import current_app, has_app_context

from config import Config
from notification_center import send_production_alert
from platforms import http_client
from platforms.base_handler import BaseHandler
from platforms.facebook import comments as fb_comments
from platforms.http_client import safe_post

logger = logging.getLogger(__name__)


class FacebookHandler(BaseHandler):
    platform_id = 1
    # النسخة من Config.FB_API_VERSION. الافتراضي هو القديم عشان السلوك ميتغيرش
    # لحد ما تراجع الـ changelog وتحدّد النسخة الجديدة.
    API_VERSION = getattr(Config, "FB_API_VERSION", "v19.0")

    MAX_FB_TEXT_LEN = 2000

    def __init__(self, page):
        super().__init__(page)
        self.base_url = f"https://graph.facebook.com/{self.API_VERSION}"
        # الـ token في الـ header مش في الـ URL، عشان ميظهرش في رسائل الأخطاء واللوجز
        self.headers = {"Authorization": f"Bearer {self.token}"}

    @property
    def platform_name(self) -> str:
        try:
            return self.page.platform.name
        except AttributeError:
            return "Facebook"

    def _post(self, path: str, payload: dict, recipient_id=None, alert: bool = True):
        return safe_post(
            f"{self.base_url}{path}",
            label="Facebook",
            page_id=self.page_id,
            recipient_id=recipient_id,
            alert=alert,
            json=payload,
            headers=self.headers,
            allow_redirects=False,
        )

    # ── text ─────────────────────────────────────────────────────────────────

    def _split_text(self, text: str, max_len: int = None):
        """يقسم النص لأجزاء كل جزء أقل من أو يساوي الحد الأقصى، من غير ما يقطع كلمة نص نص."""
        max_len = max_len or self.MAX_FB_TEXT_LEN
        text = text.strip()
        if len(text) <= max_len:
            return [text]

        parts = []
        while len(text) > max_len:
            split_at = text.rfind("\n\n", 0, max_len)
            if split_at == -1:
                split_at = text.rfind("\n", 0, max_len)
            if split_at == -1:
                split_at = text.rfind(" ", 0, max_len)
            if split_at == -1:
                split_at = max_len
            parts.append(text[:split_at].strip())
            text = text[split_at:].strip()
        if text:
            parts.append(text)
        return parts

    @staticmethod
    def _send_result(response):
        if response is None:
            return {"success": False, "message_id": None, "outcome": "unknown", "error": "No response"}
        status = response.status_code
        if not 200 <= status < 300:
            return {"success": False, "message_id": None, "outcome": "unknown" if status >= 500 or status in (408, 429) else "rejected", "error": f"HTTP {status}"}
        try:
            data = response.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict) or data.get("error"):
            return {"success": False, "message_id": None, "outcome": "unknown", "error": "Invalid platform response"}
        mid = data.get("message_id")
        mid = mid.strip() if isinstance(mid, str) else None
        return {"success": True, "message_id": mid or None, "outcome": "accepted" if mid else "accepted_without_id"}

    def send(self, recipient_id: str, text: str):
        if not text or not text.strip():
            return {"success": False, "message_id": None, "outcome": "rejected", "error": "Empty text", "parts": []}
        parts = []
        chunks = self._split_text(text)
        for chunk in chunks:
            result = self._send_result(self._post("/me/messages", {
                "messaging_type": "RESPONSE", "recipient": {"id": recipient_id},
                "message": {"text": chunk},
            }, recipient_id))
            parts.append({**result, "content": chunk})
            if not result["success"] or not result["message_id"]:
                break
        complete = len(parts) == len(chunks) and all(x["success"] and x["message_id"] for x in parts)
        # Single sends keep the same contract as WAHA; multi-part sends expose every ID.
        if len(chunks) == 1:
            return {**parts[0], "parts": parts}
        return {"success": complete, "message_id": None,
                "outcome": "accepted" if complete else "partial_or_unknown", "parts": parts,
                **({} if complete else {"error": "Not all parts confirmed"})}

    def _send_media(self, recipient_id, file_bytes, filename, mime_type, kind):
        if not file_bytes:
            return {"success": False, "message_id": None, "outcome": "rejected", "error": "Empty media"}
        with io.BytesIO(file_bytes) as buffer:
            response = safe_post(
                f"{self.base_url}/me/messages", label="Facebook Media", page_id=self.page_id,
                recipient_id=recipient_id, headers=self.headers,
                data={"messaging_type": "RESPONSE", "recipient": json.dumps({"id": recipient_id}),
                      "message": json.dumps({"attachment": {"type": kind, "payload": {"is_reusable": False}}})},
                files={"filedata": (filename, buffer, mime_type)}, timeout=(5, 30), allow_redirects=False,
            )
        return self._send_result(response)

    def send_image(self, recipient_id: str, file_bytes: bytes, filename: str = "ticket.png", mime_type: str = "image/png"):
        return self._send_media(recipient_id, file_bytes, filename, mime_type, "image")

    def send_file(self, recipient_id: str, file_bytes: bytes, filename: str, mime_type: str = "application/pdf"):
        family = mime_type.split("/", 1)[0]
        return self._send_media(recipient_id, file_bytes, filename, mime_type,
                                family if family in ("image", "audio", "video") else "file")

    # ── typing indicator ─────────────────────────────────────────────────────

    def send_typing(self, recipient_id: str):
        logger.debug("[FB TYPING] to=%s", recipient_id)
        # ثانوي: لو فشل مش بنبعت alert (وإلا كل رسالة هتعمل alerts وقت أي عطل)
        return self._post(
            "/me/messages",
            {"recipient": {"id": recipient_id}, "sender_action": "typing_on"},
            recipient_id,
            alert=False,
        )

    # ── comments (delegated to platforms/facebook/comments.py) ───────────────

    def handle_comment(self, comment_id: str, page_id: str):
        return fb_comments.handle_comment(comment_id, page_id, self.base_url, self.token)

    def react_to_comment(self, comment_id: str):
        return fb_comments.react_to_comment(comment_id, self.base_url, self.headers)

    def reply_to_comment(self, comment_id: str, static_message: str = "شكراً على تعليقك! راسلنا خاصةً للمساعدة. 🙏"):
        return fb_comments.reply_to_comment(comment_id, self.base_url, self.headers, self.page_id, static_message)

    def send_private_reply(self, page_id, token: str, comment_id: str, text: str):
        return fb_comments.send_private_reply(page_id, token, comment_id, text, self.base_url)

    # ── parsing ──────────────────────────────────────────────────────────────

    def parse_message(self, payload, page_id):
        from platforms.facebook.parser import parse_facebook_message
        return parse_facebook_message(
            payload,
            page_id,
            platform_id=self.platform_id,
            platform_name=self.platform_name,
        )

    # ── media download ───────────────────────────────────────────────────────

    def download_media(self, media: dict, media_type: str = "media") -> bytes | None:
        try:
            url = media.get("url") if isinstance(media, dict) else None
            if not url:
                return None
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            # Only Meta CDN hosts, HTTPS, and no redirects or bearer token.
            allowed = ("fbcdn.net", "fbsbx.com", "facebook.com", "cdninstagram.com")
            if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
                    or not any(host == domain or host.endswith("." + domain) for domain in allowed)):
                raise ValueError("Untrusted Facebook media URL")
            limit = int(current_app.config.get("MESSAGE_MEDIA_MAX_BYTES", 25 * 1024 * 1024)) if has_app_context() else 25 * 1024 * 1024
            with http_client.session.get(url, timeout=(5, 30), stream=True, allow_redirects=False) as response:
                if not 200 <= response.status_code < 300:
                    raise ValueError(f"HTTP {response.status_code}")
                length = response.headers.get("Content-Length")
                if limit <= 0 or (length and int(length) > limit):
                    raise ValueError("Media exceeds size limit")
                body = bytearray()
                for chunk in response.iter_content(chunk_size=65536):
                    if len(body) + len(chunk) > limit:
                        raise ValueError("Media exceeds size limit")
                    body.extend(chunk)
                return bytes(body) if body else None
        except Exception as exc:
            logger.warning("[FacebookHandler] media download failed | error_type=%s", type(exc).__name__)
            try:
                send_production_alert(subject="Facebook Media Download Failure", body_or_error=type(exc).__name__, context={"page_id": self.page_id, "media_type": media_type})
            except Exception:
                logger.warning("[FacebookHandler] media alert failed")
            return None
