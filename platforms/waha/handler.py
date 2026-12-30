import base64
import logging
import os
import re
from urllib.parse import quote, unquote, urlparse

from flask import current_app, has_app_context

from notification_center import send_production_alert
from platforms import http_client
from platforms.base_handler import BaseHandler
from platforms.http_client import safe_post
from platforms.waha.instance_resolver import resolve_base_url


logger = logging.getLogger(__name__)


class WahaHandler(BaseHandler):

    platform_id = 2

    def __init__(self, page):
        super().__init__(page)

        self.base_url = resolve_base_url(
            getattr(page, "page_id", None)
        )

        self.session = "default"

        self.headers = {
            "Content-Type": "application/json",
            "X-Api-Key": os.environ.get("WAHA_API_KEY", ""),
        }

    @property
    def platform_name(self) -> str:
        try:
            return self.page.platform.name
        except AttributeError:
            return "WhatsApp"

    # ==================================================
    # HTTP REQUESTS
    # ==================================================

    def _post(
        self,
        endpoint: str,
        payload: dict,
        alert: bool = True,
    ):
        return safe_post(
            f"{self.base_url}{endpoint}",
            label="WAHA",
            page_id=self.page_id,
            recipient_id=payload.get("chatId"),
            alert=alert,
            json=payload,
            headers=self.headers,
            allow_redirects=False,
        )

    # ==================================================
    # SEND RESULT
    # ==================================================

    @staticmethod
    def _send_result(response) -> dict:

        if response is None:
            return {
                "success": False,
                "message_id": None,
                "error": "Request outcome unknown",
                "outcome": "unknown",
            }

        if not 200 <= response.status_code < 300:
            return {
                "success": False,
                "message_id": None,
                "error": f"HTTP {response.status_code}",
                "outcome": (
                    "unknown"
                    if response.status_code >= 500
                    or response.status_code in (408, 429)
                    else "rejected"
                ),
            }

        try:
            data = response.json()
        except ValueError:
            data = None

        if isinstance(data, dict) and (
            data.get("success") is False or data.get("error")
        ):
            return {
                "success": False,
                "message_id": None,
                "error": "WAHA reported an error",
                "outcome": "unknown",
            }

        message_id = None

        if isinstance(data, dict):

            # Standard WAHA response.

            for value in (
                data.get("id"),
                data.get("message_id"),
            ):

                if isinstance(value, dict):
                    value = value.get("_serialized")

                if isinstance(value, str) and value.strip():
                    message_id = value.strip()
                    break

            # NOWEB raw message response.
            # Supports direct key and wrapped _data.key.

            if not message_id:

                raw_data = data.get("_data")

                keys = [data.get("key")]

                if isinstance(raw_data, dict):
                    keys.append(raw_data.get("key"))

                for key in keys:

                    if not isinstance(key, dict):
                        continue

                    raw_id = key.get("id")

                    remote_jid = key.get("remoteJid")

                    if not (
                        isinstance(raw_id, str)
                        and raw_id.strip()
                        and isinstance(remote_jid, str)
                        and remote_jid.strip()
                        and key.get("fromMe") is True
                    ):
                        continue

                    remote_jid = remote_jid.strip()

                    if remote_jid.endswith("@s.whatsapp.net"):

                        remote_jid = (
                            remote_jid.removesuffix(
                                "@s.whatsapp.net"
                            )
                            + "@c.us"
                        )

                    # Normalize direct WhatsApp messages only.

                    if remote_jid.endswith(("@lid", "@c.us")):

                        message_id = (
                            f"true_{remote_jid}_{raw_id.strip()}"
                        )

                        break

        if not message_id:

            # Do not invent an ID or automatically resend
            # an already accepted message.

            logger.warning(
                "[WAHA SEND] HTTP accepted but message ID unavailable "
                "| response_type=%s | response_keys=%s",
                type(data).__name__,
                list(data.keys())
                if isinstance(data, dict)
                else [],
            )

            return {
                "success": True,
                "message_id": None,
                "outcome": "accepted_without_id",
            }

        logger.info(
            "[WAHA SEND] Message accepted | id=%s",
            message_id,
        )

        return {
            "success": True,
            "message_id": message_id,
            "outcome": "accepted",
        }

    # ==================================================
    # SEND MEDIA
    # ==================================================

    def _send_media(
        self,
        endpoint: str,
        recipient_id: str,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
    ):

        if not file_bytes:
            return {
                "success": False,
                "message_id": None,
                "error": "Empty media",
                "outcome": "rejected",
            }

        response = self._post(
            endpoint,
            {
                "session": self.session,
                "chatId": recipient_id,
                "file": {
                    "mimetype": mime_type,
                    "filename": filename,
                    "data": base64.b64encode(
                        file_bytes
                    ).decode("utf-8"),
                },
            },
        )

        return self._send_result(response)

    # ==================================================
    # SEND TEXT
    # ==================================================

    def send(
        self,
        recipient_id: str,
        text: str,
    ):

        if not text or not text.strip():
            return {
                "success": False,
                "message_id": None,
                "error": "Empty text",
                "outcome": "rejected",
            }

        response = self._post(
            "/api/sendText",
            {
                "session": self.session,
                "chatId": recipient_id,
                "text": str(text),
            },
        )

        return self._send_result(response)

    # ==================================================
    # SEND IMAGE
    # ==================================================

    def send_image(
        self,
        recipient_id: str,
        file_bytes: bytes,
        filename: str = "ticket.png",
        mime_type: str = "image/png",
    ):

        return self._send_media(
            "/api/sendImage",
            recipient_id,
            file_bytes,
            filename,
            mime_type,
        )

    # ==================================================
    # SEND FILE
    # ==================================================

    def send_file(
        self,
        recipient_id: str,
        file_bytes: bytes,
        filename: str,
        mime_type: str = "application/pdf",
    ):

        return self._send_media(
            "/api/sendFile",
            recipient_id,
            file_bytes,
            filename,
            mime_type,
        )

    # ==================================================
    # TYPING INDICATOR
    # ==================================================

    def send_typing(self, recipient_id: str):

        return self._post(
            "/api/startTyping",
            {
                "session": self.session,
                "chatId": recipient_id,
            },
            alert=False,
        )

    # ==================================================
    # MEDIA URL VALIDATION
    # ==================================================

    def _is_own_host(self, url: str) -> bool:

        target = urlparse(url)

        base = urlparse(self.base_url)

        return (
            target.scheme,
            target.netloc,
        ) == (
            base.scheme,
            base.netloc,
        )

    def _media_url(self, url: str) -> str:

        """
        Use the configured WAHA instance, never the payload's host.

        WAHA may advertise localhost or a public hostname
        in its webhook.

        Only its /api/files/ paths are accepted.
        External URLs are not fetched.
        """

        parsed = urlparse(url)

        if (
            parsed.scheme not in ("", "http", "https")
            or parsed.params
        ):
            raise ValueError("Invalid media URL")

        path = unquote(
            parsed.path,
            errors="strict",
        )

        if (
            not path.startswith("/api/files/")
            or not path[len("/api/files/"):]
        ):
            raise ValueError("Invalid media path")

        if (
            "%" in path
            or "\\" in path
            or any(
                ord(c) < 32 or ord(c) == 127
                for c in path
            )
        ):
            raise ValueError("Invalid media path")

        if any(
            part in ("", ".", "..")
            for part in path.split("/")[1:]
        ):
            raise ValueError("Invalid media path")

        return (
            self.base_url.rstrip("/")
            + quote(path, safe="/@-_.~")
        )

    # ==================================================
    # MEDIA SIZE LIMIT
    # ==================================================

    @staticmethod
    def _max_media_bytes() -> int:

        default = 25 * 1024 * 1024

        if has_app_context():

            return int(
                current_app.config.get(
                    "MESSAGE_MEDIA_MAX_BYTES",
                    default,
                )
            )

        return default

    # ==================================================
    # DOWNLOAD MEDIA
    # ==================================================

    def download_media(
        self,
        media: dict,
        media_type: str = "media",
    ):

        try:

            if not isinstance(media, dict):
                return None

            max_bytes = self._max_media_bytes()

            if max_bytes <= 0:
                raise ValueError("Invalid media size limit")

            # Base64 media.

            if media.get("data"):

                encoded = media["data"]

                if (
                    not isinstance(encoded, (str, bytes))
                    or len(encoded)
                    > 4 * ((max_bytes + 2) // 3)
                ):
                    raise ValueError(
                        "Invalid or oversized base64 media"
                    )

                content = base64.b64decode(
                    encoded,
                    validate=True,
                )

                if (
                    not content
                    or len(content) > max_bytes
                ):
                    raise ValueError(
                        "Empty or oversized media"
                    )

                return content

            # Remote media URL.

            url = media.get("url")

            if not url:
                return None

            download_url = self._media_url(url)

            timeout = (
                (5, 30)
                if media_type in (
                    "pdf",
                    "document",
                    "voice",
                    "audio",
                    "video",
                    "file",
                )
                else (5, 15)
            )

            with http_client.session.get(
                download_url,
                headers=self.headers,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
            ) as response:

                if not 200 <= response.status_code < 300:

                    raise ValueError(
                        f"WAHA media HTTP {response.status_code}"
                    )

                length = response.headers.get(
                    "Content-Length"
                )

                if length and int(length) > max_bytes:

                    raise ValueError(
                        "Media exceeds size limit"
                    )

                content = bytearray()

                for chunk in response.iter_content(
                    chunk_size=64 * 1024
                ):

                    if len(content) + len(chunk) > max_bytes:

                        raise ValueError(
                            "Media exceeds size limit"
                        )

                    content.extend(chunk)

                return bytes(content) if content else None

        except Exception as exc:

            # Do not log private payloads, URLs or API keys.

            error_type = type(exc).__name__

            logger.warning(
                "[WAHA DOWNLOAD] Failed "
                "| page_id=%s | error_type=%s",
                self.page_id,
                error_type,
            )

            try:

                send_production_alert(
                    subject="WAHA Media Download Error",
                    body_or_error=(
                        f"Media download failed: {error_type}"
                    ),
                    context={
                        "page_id": self.page_id,
                    },
                )

            except Exception:

                logger.warning(
                    "[WAHA DOWNLOAD] Alert failed"
                )

            return None

    # ==================================================
    # RESOLVE WHATSAPP PHONE NUMBER
    # ==================================================

    def resolve_phone_number(
        self,
        sender_id: str,
    ) -> str | None:

        """
        Resolve a WhatsApp ID to an international
        phone number, never a LID.
        """

        if not isinstance(sender_id, str):
            return None

        sender_id = sender_id.strip()

        try:

            # Resolve WhatsApp LID.

            if sender_id.endswith("@lid"):

                lid = sender_id.split("@", 1)[0]

                if not lid.isascii() or not lid.isdigit():
                    return None

                url = (
                    f"{self.base_url.rstrip('/')}/api/"
                    f"{quote(self.session, safe='')}/lids/"
                    f"{quote(lid, safe='')}"
                )

                response = http_client.session.get(
                    url,
                    headers=self.headers,
                    timeout=(5, 10),
                    allow_redirects=False,
                )

                if response.status_code != 200:

                    logger.warning(
                        "[WAHA PHONE] Resolution failed "
                        "| status=%s",
                        response.status_code,
                    )

                    return None

                data = response.json()

                if not isinstance(data, dict):
                    return None

                returned_lid = data.get("lid")

                if (
                    returned_lid is not None
                    and returned_lid not in (
                        lid,
                        sender_id,
                    )
                ):
                    return None

                phone_id = data.get("pn")

            # Direct phone number ID.

            elif sender_id.endswith(
                ("@c.us", "@s.whatsapp.net")
            ):

                phone_id = sender_id

            else:
                return None

            if not isinstance(phone_id, str):
                return None

            phone_id = phone_id.strip()

            if (
                "@" in phone_id
                and not phone_id.endswith(
                    ("@c.us", "@s.whatsapp.net")
                )
            ):
                return None

            phone_number = phone_id.split("@", 1)[0]

            if not phone_number.startswith("+"):

                phone_number = f"+{phone_number}"

            if not re.fullmatch(
                r"\+[1-9][0-9]{1,14}",
                phone_number,
            ):
                return None

            return phone_number

        except Exception as exc:

            logger.warning(
                "[WAHA PHONE] Resolution error | type=%s",
                type(exc).__name__,
            )

            return None

    # ==================================================
    # RESOLVE CONTACT ALIASES
    # ==================================================

    def resolve_contact_aliases(self, chat_id):

        """
        Return only provider-confirmed aliases.
        Never infer a phone number from a LID.
        """

        if (
            not isinstance(chat_id, str)
            or not chat_id.endswith(("@lid", "@c.us"))
        ):
            return {chat_id} if chat_id else set()

        aliases = {chat_id}

        kind = (
            "lid"
            if chat_id.endswith("@lid")
            else "pn"
        )

        path = quote(chat_id, safe="")

        if kind == "pn":
            path = "pn/" + path

        try:

            response = http_client.session.get(
                f"{self.base_url}/api/{self.session}/lids/{path}",
                headers=self.headers,
                timeout=(2, 3),
                allow_redirects=False,
            )

            if response.status_code == 200:

                data = response.json()

                if (
                    isinstance(data, dict)
                    and data.get(kind) == chat_id
                ):

                    other = data.get(
                        "pn" if kind == "lid" else "lid"
                    )

                    suffix = (
                        "@c.us"
                        if kind == "lid"
                        else "@lid"
                    )

                    if (
                        isinstance(other, str)
                        and other.endswith(suffix)
                        and other.split("@", 1)[0].isdigit()
                    ):

                        aliases.add(other)

        except Exception:

            logger.debug(
                "[WAHA] Contact alias unavailable"
            )

        return aliases

    # ==================================================
    # PARSE INCOMING MESSAGE
    # ==================================================

    def parse_message(self, payload, page_id):

        from platforms.waha.parser import parse_waha_message

        return parse_waha_message(
            payload,
            page_id,
            platform_id=self.platform_id,
            platform_name=self.platform_name,
        )