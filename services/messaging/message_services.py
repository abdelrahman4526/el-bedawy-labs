import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from flask import current_app
from sqlalchemy.exc import IntegrityError

from models.models import db, Client, Message, Page

logger = logging.getLogger(__name__)


class PartialDispatchError(RuntimeError):
    """Some outbound messages were accepted and saved before a later failure."""

    def __init__(self, message, sent_messages):
        super().__init__(message)
        self.sent_messages = sent_messages


class MessageService:

    def __init__(self, platform_id, page_id, sender_id):
        self.platform_id = int(platform_id)
        self.page_id = str(page_id)
        self.sender_id = str(sender_id)

    # ==================================================
    # BASE QUERY
    # ==================================================

    def _query(self):
        return Message.query.filter_by(
            platform_id=self.platform_id,
            page_id=self.page_id,
            sender_id=self.sender_id,
        )

    @staticmethod
    def _utc_naive(value):
        """MySQL DATETIME stores UTC without timezone information."""
        if value is None:
            return None
        if value.tzinfo is None:
            return value  # values already read from MySQL are UTC
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    # ==================================================
    # MEDIA MANAGEMENT
    # ==================================================

    def _media_dir(self):
        root = Path(current_app.config.get("MESSAGE_MEDIA_ROOT") or (
            Path(current_app.instance_path) / "media"
        )).resolve()
        key = json.dumps(
            [self.platform_id, self.page_id, self.sender_id],
            ensure_ascii=False,
        )
        scope = hashlib.sha256(key.encode("utf-8")).hexdigest()
        directory = (root / scope).resolve()
        if directory.parent != root:
            raise ValueError("Invalid media directory")
        return directory

    @staticmethod
    def _sniff_mime_and_ext(file_bytes, mime_type=None):
        """Recognize common image, audio, video and PDF containers."""
        hint = (mime_type or "").split(";", 1)[0].strip().lower()
        if file_bytes.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", ".jpg"
        if file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", ".png"
        if file_bytes.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif", ".gif"
        if file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WEBP":
            return "image/webp", ".webp"
        if file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WAVE":
            return "audio/wav", ".wav"
        if file_bytes.startswith(b"OggS"):
            if b"theora" in file_bytes[:4096] or hint == "video/ogg":
                return "video/ogg", ".ogv"
            return "audio/ogg", ".ogg"
        if file_bytes.startswith(b"#!AMR-WB\n"):
            return "audio/amr-wb", ".awb"
        if file_bytes.startswith(b"#!AMR\n"):
            return "audio/amr", ".amr"
        if file_bytes.startswith(b"fLaC"):
            return "audio/flac", ".flac"
        if len(file_bytes) >= 2 and file_bytes[0] == 0xff:
            if file_bytes[1] & 0xf6 == 0xf0:
                return "audio/aac", ".aac"
            if file_bytes[1] & 0xe0 == 0xe0:
                return "audio/mpeg", ".mp3"
        if file_bytes.startswith(b"ID3"):
            return "audio/mpeg", ".mp3"
        if file_bytes[4:8] == b"ftyp":
            if hint in ("audio/mp4", "audio/m4a", "audio/x-m4a") or file_bytes[8:12] in (b"M4A ", b"M4B "):
                return "audio/mp4", ".m4a"
            return "video/mp4", ".mp4"
        if file_bytes.startswith(b"\x1a\x45\xdf\xa3"):
            return ("audio/webm", ".webm") if hint == "audio/webm" else ("video/webm", ".webm")
        if file_bytes.startswith(b"%PDF-"):
            return "application/pdf", ".pdf"
        return None, ""

    def save_media_file(self, file_bytes, filename=None, mime_type=None):
        """Save original bytes privately and return JSON-serializable metadata."""
        if not isinstance(file_bytes, bytes) or not file_bytes:
            raise ValueError("Empty or invalid media")

        max_bytes = int(current_app.config.get("MESSAGE_MEDIA_MAX_BYTES", 25 * 1024 * 1024))
        if len(file_bytes) > max_bytes:
            raise ValueError("Media exceeds the configured size limit")

        detected_mime, extension = self._sniff_mime_and_ext(file_bytes, mime_type)
        if not detected_mime:
            raise ValueError("Unsupported media format")

        media_id = uuid4().hex
        stored_name = f"{media_id}{extension}"
        # The original name is display metadata only; never use it as a path.
        display_name = re.split(r"[/\\]", str(filename or ""))[-1]
        display_name = "".join(c for c in display_name if c.isprintable())[:200]

        directory = self._media_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / stored_name
        try:
            with path.open("xb") as file:
                file.write(file_bytes)
        except Exception:
            # UUID names are unique; cleanup an incomplete write.
            path.unlink(missing_ok=True)
            raise

        kind = detected_mime.split("/", 1)[0]
        return {
            "media_id": media_id,
            "type": kind if kind in ("image", "audio", "video") else "document",
            "file_path": stored_name,
            "file_name": display_name or stored_name,
            "mime_type": detected_mime,
            "file_size": len(file_bytes),
        }

    def download_media(self, handler, media, media_type="media"):
        """Download via a platform handler and archive the original bytes.

        Call only for media from a verified webhook, never a user-supplied URL.
        Returns metadata for Message.attachments. Raises on failure.
        """
        file_bytes = handler.download_media(media, media_type=media_type)
        if not file_bytes:
            raise RuntimeError("Platform media download failed")
        return self.save_media_file(
            file_bytes,
            filename=media.get("filename") or media.get("file_name"),
            mime_type=media.get("mimetype") or media.get("mime_type"),
        )

    def _media_path(self, file_path):
        """Resolve only a generated filename within this conversation's directory."""
        if not isinstance(file_path, str) or not re.fullmatch(r"[0-9a-f]{32}\.[a-z0-9]{1,5}", file_path):
            raise ValueError("Invalid media path")
        directory = self._media_dir()
        path = (directory / file_path).resolve()
        if path.parent != directory:
            raise ValueError("Invalid media path")
        return path

    def get_media(self, message_id, media_id):
        """Return (Path, metadata) for an attachment belonging to this conversation.

        message_id is the INTERNAL Message.id. The route must separately check
        the logged-in user's permission to access this conversation.
        """
        message = self.get_message_by_id(message_id)
        if message is None:
            return None
        for attachment in message.attachments or []:
            if not isinstance(attachment, dict) or attachment.get("media_id") != media_id:
                continue
            path = self._media_path(attachment.get("file_path"))
            if path.is_file():
                return path, attachment
        return None

    def _delete_media_file(self, attachment):
        """Cleanup a newly created, UNREFERENCED file only (not a public API)."""
        try:
            self._media_path(attachment.get("file_path")).unlink(missing_ok=True)
        except (OSError, ValueError):
            logger.exception("[MessageService] Media cleanup failed")

    # ==================================================
    # SAVE MESSAGE
    # ==================================================

    def save_message(
        self,
        sender_type,
        content=None,
        message_id=None,
        message_type="text",
        attachments=None,
        delivery_status=None,
        created_at=None,
    ):
        if sender_type not in ("customer", "ai", "human"):
            raise ValueError("Invalid sender_type")

        direction = "inbound" if sender_type == "customer" else "outbound"
        message_id = str(message_id).strip() if message_id is not None else None
        message_id = message_id or None
        created_at = created_at or datetime.now(timezone.utc)
        if created_at.tzinfo is None or created_at.utcoffset() is None:
            raise ValueError("created_at must include timezone")
        created_at = self._utc_naive(created_at)

        try:
            client = Client.query.filter_by(
                platform_id=self.platform_id,
                page_id=self.page_id,
                sender_id=self.sender_id,
            ).populate_existing().with_for_update().one()

            if message_id is not None:
                # A locking read avoids a stale MySQL REPEATABLE READ snapshot.
                existing_message = self._query().filter_by(
                    message_id=message_id
                ).populate_existing().with_for_update().first()
                if existing_message is not None:
                    db.session.commit()
                    return existing_message, False

            message = Message(
                platform_id=self.platform_id,
                page_id=self.page_id,
                sender_id=self.sender_id,
                message_id=message_id,
                sender_type=sender_type,
                direction=direction,
                content=content,
                message_type=message_type,
                attachments=attachments or [],
                delivery_status=delivery_status,
                created_at=created_at,
            )
            db.session.add(message)

            last_message_at = self._utc_naive(client.last_message_at)
            if last_message_at is None or created_at > last_message_at:
                client.last_message_at = created_at

            if direction == "inbound":
                client.unread_count = (client.unread_count or 0) + 1

            db.session.commit()
            return message, True

        except IntegrityError:
            db.session.rollback()
            if message_id is not None:
                existing_message = self.get_message_by_external_id(message_id)
                if existing_message is not None:
                    return existing_message, False
            raise
        except Exception:
            db.session.rollback()
            logger.exception("[MessageService.save_message] failed")
            raise

    # ==================================================
    # MANUAL MESSAGING
    # ==================================================

    @staticmethod
    def _sent_message_id(response):
        """Support current requests.Response and the planned result dict."""
        if hasattr(response, "ok"):
            if not response.ok:
                raise RuntimeError(f"Platform rejected message (HTTP {response.status_code})")
            try:
                response = response.json()
            except ValueError as exc:
                raise RuntimeError("Platform accepted request but returned no readable message ID; verify before retrying") from exc
        if isinstance(response, dict):
            if response.get("success") is False or response.get("error"):
                raise RuntimeError("Platform rejected message")
            value = response.get("message_id") or response.get("id")
            if isinstance(value, dict):
                value = value.get("_serialized")
        elif isinstance(response, str):
            value = response
        else:
            value = None
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
        raise RuntimeError("Send outcome or message ID unavailable; verify conversation before retrying")

    def _persist_agent_message(self, client_service, response, content=None, attachment=None):
        external_id = self._sent_message_id(response)
        message, created = self.save_message(
            sender_type="human",
            content=content,
            message_id=external_id,
            message_type=attachment["type"] if attachment else "text",
            attachments=[attachment] if attachment else [],
            delivery_status="sent",
        )
        if message.sender_type != "human" or message.direction != "outbound":
            raise RuntimeError("External message ID conflicts with another message")

        # An outbound echo may have arrived before this API response. Keep the
        # original row, and enrich it with our locally archived attachment.
        if not created and attachment:
            try:
                locked = self._query().filter_by(id=message.id).populate_existing().with_for_update().one()
                existing = list(locked.attachments or [])
                if not any(isinstance(item, dict) and item.get("media_id") for item in existing):
                    locked.attachments = [attachment]
                    locked.message_type = attachment["type"]
                    db.session.commit()
                    message = locked
                else:
                    db.session.commit()
                    self._delete_media_file(attachment)
            except Exception:
                db.session.rollback()
                raise

        # The current webhook intentionally does NOT sync provisional echoes.
        # Store the staff reply without pretending it was generated by the AI.
        try:
            memory_text = content or f"[{attachment['type']}]"
            client_service.save_chat_exchange(
                user_message="",
                bot_reply=memory_text,
                sender_type="human",
            )
        except Exception:
            db.session.rollback()
            logger.exception("[MessageService] Human reply saved; AI memory update failed")
        return message

    def send_agent_message(self, text=None, file_bytes=None, filename=None, mime_type=None):
        """Send a staff reply. Returns one Message per accepted platform send.

        If both media and text are present they are sent and recorded separately.
        A PartialDispatchError exposes already archived messages on later failure.
        The caller must authorize staff access BEFORE invoking this method.
        """
        from platforms.registry import get_handler
        from services.messaging.client_services import ClientService

        text = (text or "").strip()
        if not text and not file_bytes:
            raise ValueError("Cannot send an empty message")

        page = Page.query.filter_by(platform_id=self.platform_id, page_id=self.page_id).first()
        if page is None:
            raise ValueError("Page not found")

        client_service = ClientService(
            platform_id=self.platform_id,
            page_id=self.page_id,
            sender_id=self.sender_id,
        )
        client_service.get_or_create_client()
        handler = get_handler(self.platform_id, page)
        attachment = None
        if file_bytes:
            attachment = self.save_media_file(file_bytes, filename, mime_type)
            if attachment["type"] != "image" and not callable(getattr(handler, "send_file", None)):
                self._delete_media_file(attachment)
                raise ValueError("This platform does not support sending files")

        # Same behavior as the reference InboxService: a staff reply pauses AI.
        # Do not undo this on send failure; the employee explicitly took over.
        try:
            client_service.update_handover(True)
        except Exception:
            if attachment:
                self._delete_media_file(attachment)
            raise

        sent_messages = []
        try:
            if attachment:
                send = handler.send_image if attachment["type"] == "image" else handler.send_file
                response = send(
                    recipient_id=self.sender_id,
                    file_bytes=file_bytes,
                    filename=attachment["file_name"],
                    mime_type=attachment["mime_type"],
                )
                sent_messages.append(self._persist_agent_message(client_service, response, attachment=attachment))

            if text:
                # The existing Facebook handler returns only the last response
                # for a long message. Send each of its chunks separately here.
                splitter = getattr(handler, "_split_text", None)
                chunks = splitter(text) if callable(splitter) else [text]
                for chunk in chunks:
                    if not chunk:
                        continue
                    response = handler.send(self.sender_id, chunk)
                    sent_messages.append(self._persist_agent_message(client_service, response, content=chunk))

            return sent_messages
        except Exception as exc:
            db.session.rollback()
            # A timeout or DB failure may follow an accepted send. Keep the
            # file for reconciliation; do not automatically resend or delete it.
            logger.exception("[MessageService.send_agent_message] dispatch or archive failed")
            if sent_messages:
                raise PartialDispatchError("بعض الرسائل اتبعتت واتحفظت. راجع المحادثة قبل إعادة الإرسال.", sent_messages) from exc
            raise

    # ==================================================
    # GET CONVERSATION MESSAGES
    # ==================================================

    def get_messages(self, page_num=1, per_page=50):
        return self._query().order_by(
            Message.created_at.desc(), Message.id.desc()
        ).paginate(page=page_num, per_page=per_page, error_out=False)

    def get_message_by_id(self, message_id):
        return self._query().filter_by(id=message_id).first()

    def get_message_by_external_id(self, message_id):
        if message_id is None:
            return None
        return self._query().filter_by(message_id=str(message_id)).first()

    def get_last_message(self):
        return self._query().order_by(Message.created_at.desc(), Message.id.desc()).first()

    # ==================================================
    # UPDATE DELIVERY STATUS
    # ==================================================

    def update_delivery_status(self, message_id, delivery_status):
        valid_statuses = ("pending", "sent", "delivered", "read", "failed")
        if delivery_status not in valid_statuses:
            raise ValueError("Invalid delivery status")
        if message_id is None:
            return None

        try:
            message = self._query().filter_by(
                message_id=str(message_id), direction="outbound"
            ).populate_existing().with_for_update().first()
            if message is None:
                db.session.rollback()
                return None

            status_order = {"pending": 0, "sent": 1, "delivered": 2, "read": 3}
            current_status = message.delivery_status
            if (
                current_status in status_order
                and delivery_status in status_order
                and status_order[delivery_status] < status_order[current_status]
            ) or (delivery_status == "failed" and current_status in ("delivered", "read")):
                db.session.commit()
                return message

            message.delivery_status = delivery_status
            db.session.commit()
            return message
        except Exception:
            db.session.rollback()
            logger.exception("[MessageService.update_delivery_status] failed")
            raise

    # ==================================================
    # MESSAGE COUNT
    # ==================================================

    def get_messages_count(self) -> int:
        return self._query().count()
