import logging

from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError

from models.models import db, Client, Message

logger = logging.getLogger(__name__)


class MessageService:

    def __init__(self, platform_id, page_id, sender_id):

        self.platform_id = platform_id
        self.page_id = str(page_id)
        self.sender_id = str(sender_id)

    # ==================================================
    # BASE QUERY
    # ==================================================

    def _query(self):

        return Message.query.filter_by(
            platform_id=self.platform_id,
            page_id=self.page_id,
            sender_id=self.sender_id
        )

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
        created_at=None
    ):

        if sender_type not in ("customer", "ai", "human"):
            raise ValueError("Invalid sender_type")

        direction = (
            "inbound"
            if sender_type == "customer"
            else "outbound"
        )

        message_id = (
            str(message_id)
            if message_id is not None
            else None
        )

        created_at = created_at or datetime.now(timezone.utc)

        if created_at.tzinfo is None:
            raise ValueError("created_at must include timezone")

        try:

            # Lock client during message and inbox updates
            client = Client.query.filter_by(
                platform_id=self.platform_id,
                page_id=self.page_id,
                sender_id=self.sender_id
            ).populate_existing().with_for_update().one()

            # Prevent duplicate messages
            if message_id is not None:

                existing_message = (
                    self.get_message_by_external_id(message_id)
                )

                if existing_message:
                    db.session.commit()
                    return existing_message, False

            # Create message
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
                created_at=created_at
            )

            db.session.add(message)

            # Update last message timestamp
            if (
                client.last_message_at is None
                or created_at > client.last_message_at
            ):
                client.last_message_at = created_at

            # Increment unread messages
            if direction == "inbound":
                client.unread_count += 1

            db.session.commit()

            return message, True

        except IntegrityError:

            db.session.rollback()

            if message_id is not None:

                existing_message = (
                    self.get_message_by_external_id(message_id)
                )

                if existing_message:
                    return existing_message, False

            raise

        except Exception:

            db.session.rollback()

            logger.exception(
                "[MessageService.save_message] failed"
            )

            raise

    # ==================================================
    # GET CONVERSATION MESSAGES
    # ==================================================

    def get_messages(
        self,
        page_num=1,
        per_page=50
    ):

        return self._query().order_by(
            Message.created_at.desc(),
            Message.id.desc()
        ).paginate(
            page=page_num,
            per_page=per_page,
            error_out=False
        )

    # ==================================================
    # GET MESSAGE BY INTERNAL ID
    # ==================================================

    def get_message_by_id(self, message_id):

        return self._query().filter_by(
            id=message_id
        ).first()

    # ==================================================
    # GET MESSAGE BY PLATFORM ID
    # ==================================================

    def get_message_by_external_id(self, message_id):

        if message_id is None:
            return None

        return self._query().filter_by(
            message_id=str(message_id)
        ).first()

    # ==================================================
    # GET LAST MESSAGE
    # ==================================================

    def get_last_message(self):

        return self._query().order_by(
            Message.created_at.desc(),
            Message.id.desc()
        ).first()

    # ==================================================
    # UPDATE DELIVERY STATUS
    # ==================================================

    def update_delivery_status(
        self,
        message_id,
        delivery_status
    ):

        valid_statuses = (
            "pending",
            "sent",
            "delivered",
            "read",
            "failed"
        )

        if delivery_status not in valid_statuses:
            raise ValueError("Invalid delivery status")

        try:

            message = self._query().filter_by(
                message_id=str(message_id),
                direction="outbound"
            ).populate_existing().with_for_update().first()

            if not message:
                db.session.rollback()
                return None

            status_order = {
                "pending": 0,
                "sent": 1,
                "delivered": 2,
                "read": 3
            }

            current_status = message.delivery_status

            # Prevent outdated webhook events
            if (
                current_status in status_order
                and delivery_status in status_order
                and status_order[delivery_status]
                < status_order[current_status]
            ):
                db.session.commit()
                return message

            if (
                delivery_status == "failed"
                and current_status in ("delivered", "read")
            ):
                db.session.commit()
                return message

            message.delivery_status = delivery_status

            db.session.commit()

            return message

        except Exception:

            db.session.rollback()

            logger.exception(
                "[MessageService.update_delivery_status] failed"
            )

            raise

    # ==================================================
    # MESSAGE COUNT
    # ==================================================

    def get_messages_count(self) -> int:

        return self._query().count()