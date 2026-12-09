import logging

from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError

from models.models import db, Client, Message
from utils.trace_logger import trace_logger


logger = logging.getLogger(__name__)


class ClientService:

    def __init__(
        self,
        platform_id=None,
        page_id=None,
        sender_id=None,
        client=None
    ):
        if client is not None:
            platform_id = client.platform_id
            page_id = client.page_id
            sender_id = client.sender_id

        self.platform_id = platform_id
        self.page_id = str(page_id) if page_id is not None else None
        self.sender_id = str(sender_id) if sender_id is not None else None

        self._client = client

    @property
    def client(self):
        """Lazily load the client."""

        if (
            self._client is None
            and self.platform_id is not None
            and self.page_id
            and self.sender_id
        ):
            self._client = self.get_client()

        return self._client

    # ==================================================
    # CLIENT RETRIEVAL
    # ==================================================

    def get_client(
        self,
        platform_id=None,
        page_id=None,
        sender_id=None,
        refresh=False
    ):
        resolved_platform_id = (
            platform_id
            if platform_id is not None
            else self.platform_id
        )

        resolved_page_id = (
            str(page_id)
            if page_id is not None
            else self.page_id
        )

        resolved_sender_id = (
            str(sender_id)
            if sender_id is not None
            else self.sender_id
        )

        matches_instance = (
            resolved_platform_id == self.platform_id
            and resolved_page_id == self.page_id
            and resolved_sender_id == self.sender_id
        )

        if self._client is not None and matches_instance and not refresh:
            return self._client

        query = Client.query.filter_by(
            platform_id=resolved_platform_id,
            page_id=resolved_page_id,
            sender_id=resolved_sender_id
        )

        if refresh:
            query = query.populate_existing()

        client = query.first()

        if matches_instance:
            self._client = client

        return client

    # ==================================================
    # CREATE CLIENT
    # ==================================================

    def get_or_create_client(
        self,
        platform_id=None,
        page_id=None,
        sender_id=None,
        phone_number=None
    ):
        resolved_platform_id = (
            platform_id
            if platform_id is not None
            else self.platform_id
        )

        resolved_page_id = (
            str(page_id)
            if page_id is not None
            else self.page_id
        )

        resolved_sender_id = (
            str(sender_id)
            if sender_id is not None
            else self.sender_id
        )

        if (
            resolved_platform_id is None
            or not resolved_page_id
            or not resolved_sender_id
        ):
            raise ValueError(
                "platform_id, page_id and sender_id are required"
            )

        phone_number = (
            str(phone_number).strip()
            if phone_number is not None
            else None
        )

        client = self.get_client(
            resolved_platform_id,
            resolved_page_id,
            resolved_sender_id
        )

        if client:
            if phone_number and client.phone_number != phone_number:
                try:
                    client.phone_number = phone_number
                    db.session.commit()

                except Exception:
                    db.session.rollback()
                    logger.exception(
                        "[ClientService] Failed to update phone number"
                    )
                    raise

            return client

        client = Client(
            platform_id=resolved_platform_id,
            page_id=resolved_page_id,
            sender_id=resolved_sender_id,
            phone_number=phone_number or None,
            summary="",
            last_bot_message="",
            chat_history=[],
            handover=False,
            unread_count=0
        )

        try:
            db.session.add(client)
            db.session.commit()

        except IntegrityError:
            db.session.rollback()

            existing_client = self.get_client(
                resolved_platform_id,
                resolved_page_id,
                resolved_sender_id,
                refresh=True
            )

            if existing_client:
                return existing_client

            raise

        except Exception:
            db.session.rollback()

            logger.exception(
                "[ClientService.get_or_create_client] failed"
            )

            raise

        self._client = client
        self.platform_id = resolved_platform_id
        self.page_id = resolved_page_id
        self.sender_id = resolved_sender_id

        return client

    # ==================================================
    # AI MEMORY
    # ==================================================

    def save_chat_exchange(
        self,
        user_message,
        bot_reply,
        summary=None,
        max_history=6,
        platform_id=None,
        page_id=None,
        sender_id=None,
        sender_type="ai"
    ):
        """
        Save an exchange in the temporary AI memory.

        sender_type:
            ai    -> AI response
            human -> Human agent response
        """

        if sender_type not in ("ai", "human"):
            raise ValueError("Invalid sender_type")

        if max_history <= 0:
            raise ValueError("max_history must be greater than zero")

        platform_id = (
            platform_id
            if platform_id is not None
            else self.platform_id
        )

        page_id = (
            str(page_id)
            if page_id is not None
            else self.page_id
        )

        sender_id = (
            str(sender_id)
            if sender_id is not None
            else self.sender_id
        )

        client = self.get_or_create_client(
            platform_id,
            page_id,
            sender_id
        )

        try:
            client = Client.query.filter_by(
                platform_id=platform_id,
                page_id=page_id,
                sender_id=sender_id
            ).populate_existing().with_for_update().one()

            history = list(client.chat_history or [])

            history.append({
                "user": user_message,
                "bot": bot_reply,
                "sender_type": sender_type,
                "timestamp": datetime.now(
                    timezone.utc
                ).isoformat()
            })

            client.chat_history = history[-max_history:]

            # Update only when the reply comes from the AI
            if sender_type == "ai":
                client.last_bot_message = bot_reply

            if summary is not None:
                client.summary = summary

            db.session.commit()

        except Exception:
            db.session.rollback()

            logger.exception(
                "[ClientService.save_chat_exchange] failed"
            )

            raise

        trace_logger.log_db_operation(
            "save_chat_exchange",
            "clients",
            success=True,
            extra={
                "sender_id": trace_logger.sanitize_phone(
                    sender_id or ""
                ),
                "sender_type": sender_type,
                "has_summary": bool(summary),
                "history_len": len(client.chat_history or [])
            }
        )

        return client

    def get_chat_history(
        self,
        limit=8,
        platform_id=None,
        page_id=None,
        sender_id=None
    ):
        """Return recent archived messages in the existing AI history format."""
        if limit <= 0:
            return []

        client = self.get_client(
            platform_id, page_id, sender_id, refresh=True
        )
        if not client:
            return []

        # Read the same conversation that the Omnichannel displays.
        messages = (
            Message.query.filter_by(
                platform_id=client.platform_id,
                page_id=client.page_id,
                sender_id=client.sender_id,
            )
            .filter(Message.sender_type.in_(("customer", "human", "ai")))
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
            .all()
        )

        history = []
        for message in reversed(messages):
            text = (message.content or "").strip()
            if not text:
                kind = message.message_type or "text"
                if kind == "text":
                    continue
                text = f"[{kind} attachment; content not available as text]"

            timestamp = message.created_at
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)

            is_customer = message.sender_type == "customer"
            history.append({
                "user": text if is_customer else "",
                "bot": "" if is_customer else text,
                "sender_type": "human" if message.sender_type == "human" else "ai",
                "timestamp": timestamp.astimezone(timezone.utc).isoformat(),
            })

        # Older clients may have memory created before message archiving.
        if not messages:
            history = sorted(
                client.chat_history or [],
                key=lambda item: item.get("timestamp", ""),
            )[-limit:]

        trace_logger.log_db_operation(
            "get_chat_history",
            "messages" if messages else "clients",
            success=True,
            extra={
                "sender_id": trace_logger.sanitize_phone(client.sender_id or ""),
                "returned_exchanges": len(history),
            },
        )
        return history

    # ==================================================
    # HUMAN HANDOVER
    # ==================================================

    def update_handover(
        self,
        handover: bool,
        platform_id=None,
        page_id=None,
        sender_id=None
    ):
        """Enable or disable human handover."""

        if not isinstance(handover, bool):
            raise ValueError("handover must be a boolean")

        client = self.get_client(
            platform_id,
            page_id,
            sender_id,
            refresh=True
        )

        if not client:
            return None

        try:
            client.handover = handover

            db.session.commit()

        except Exception:
            db.session.rollback()

            logger.exception(
                "[ClientService.update_handover] failed"
            )

            raise

        trace_logger.log_db_operation(
            "update_handover",
            "clients",
            success=True,
            extra={
                "sender_id": trace_logger.sanitize_phone(
                    client.sender_id or ""
                ),
                "handover": handover
            }
        )

        return client

    def is_handover(
        self,
        platform_id=None,
        page_id=None,
        sender_id=None
    ) -> bool:
        """Check the latest handover value from the database."""

        client = self.get_client(
            platform_id,
            page_id,
            sender_id,
            refresh=True
        )

        if not client:
            raise LookupError("Client not found")

        return client.handover

    # ==================================================
    # INBOX MANAGEMENT
    # ==================================================

    @staticmethod
    def get_clients_for_page(
        platform_id,
        page_id,
        search=None,
        page_num=1,
        per_page=10,
        handover=None,
        unread_only=False
    ):
        """Get conversations for a specific platform and page."""

        query = Client.query.filter_by(
            platform_id=platform_id,
            page_id=str(page_id)
        )

        # Search by phone number or sender ID
        if search:
            query = query.filter(
                Client.phone_number.ilike(f"%{search}%")
                | Client.sender_id.ilike(f"%{search}%")
            )

        # Filter by handover
        if handover is not None:
            query = query.filter(
                Client.handover == handover
            )

        # Filter unread conversations
        if unread_only:
            query = query.filter(
                Client.unread_count > 0
            )

        # Latest conversations first
        # Latest conversations first
        query = query.order_by(
            Client.last_message_at.desc(),
            Client.sender_id.asc()
        )

        pagination = query.paginate(
            page=page_num,
            per_page=per_page,
            error_out=False
        )

        return pagination, "تم العثور على العملاء"

    # ==================================================
    # UNREAD MESSAGES
    # ==================================================

    def mark_as_read(
        self,
        platform_id=None,
        page_id=None,
        sender_id=None
    ):
        """Reset the shared unread counter."""

        client = self.get_client(
            platform_id,
            page_id,
            sender_id,
            refresh=True
        )

        if not client:
            return None

        try:
            client = Client.query.filter_by(
                platform_id=client.platform_id,
                page_id=client.page_id,
                sender_id=client.sender_id
            ).populate_existing().with_for_update().one()

            client.unread_count = 0

            db.session.commit()

        except Exception:
            db.session.rollback()

            logger.exception(
                "[ClientService.mark_as_read] failed"
            )

            raise

        return client

    # ==================================================
    # STATISTICS
    # ==================================================

    @staticmethod
    def get_total_clients_count() -> int:
        """Return the total number of registered clients."""

        try:
            return Client.query.count()

        except Exception:
            logger.exception(
                "[ClientService.get_total_clients_count] failed"
            )

            return 0