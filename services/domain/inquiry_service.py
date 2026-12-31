"""
software_services/inquiry_service.py
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from models.models import Branch, Inquiry, Page, Platform, Status, db
from sqlalchemy import and_, false, func
from services.messaging.client_services import ClientService
from services.domain.page_service import PageService
from services.shared.platform_service import PlatformService
from services.domain.tests_service import TestsService

logger = logging.getLogger(__name__)


# ── result dataclass ──────────────────────────────────────────────────────────

@dataclass
class InquiryResult:
    success: bool
    inquiry: object
    message: str


# ── service ───────────────────────────────────────────────────────────────────

class InquiryService:
    def __init__(self, inquiry_id=None, inquiry=None):
        """Initialize with an inquiry_id or a pre-loaded Inquiry instance."""
        self.inquiry_id = inquiry_id
        self._inquiry = inquiry
        if inquiry:
            self.inquiry_id = inquiry.id

    @property
    def inquiry(self):
        """Lazily load and cache the Inquiry tied to self.inquiry_id."""
        if self._inquiry is None and self.inquiry_id is not None:
            self._inquiry = db.session.get(Inquiry, self.inquiry_id)
        return self._inquiry

    # ── read ──────────────────────────────────────────────────────────────────

    @staticmethod
    def _branch_label(address):
        full = (address or "").strip()
        prefix = re.split(r"\s*[-–—]?\s*[0-9٠-٩۰-۹]", full, maxsplit=1)[0].strip()
        return prefix if len(prefix) > 4 and len(prefix.split()) >= 2 else full

    @staticmethod
    def get_source_catalog():
        """Current page-to-branch mapping, without loading platform credentials."""
        branches = [
            {"id": row.id, "name": InquiryService._branch_label(row.address), "address": row.address}
            for row in db.session.query(Branch.id, Branch.address).order_by(Branch.id).all()
        ]
        names = {row["id"]: row["name"] for row in branches}
        addresses = {row["id"]: row["address"] for row in branches}
        rows = (
            db.session.query(Page.laboratory_id, Platform.name, Page.page_id, Branch.id)
            .join(Platform, Page.platform_id == Platform.id)
            .outerjoin(Branch, and_(
                Branch.id == Page.branch_id,
                Branch.laboratory_id == Page.laboratory_id,
            ))
            .all()
        )
        mapping = {}
        for lab_id, platform, page_id, branch_id in rows:
            platform = (platform or "").strip().lower()
            if platform not in ("facebook", "whatsapp") or not page_id:
                continue
            key = (lab_id, platform, str(page_id))
            if key in mapping and mapping[key] != branch_id:
                # Conflicting platform mappings must never be attributed to a branch.
                mapping[key] = None
            else:
                mapping[key] = branch_id
        return {"branches": branches, "names": names, "addresses": addresses, "mapping": mapping}

    @staticmethod
    def attach_source_info(inquiry, source_catalog):
        """Display-only metadata: do not modify the original routing source."""
        raw = (inquiry.comes_from or "").strip()
        parts = raw.split(":", 2)
        platform = parts[0].strip().lower()
        inquiry.source_platform = platform if platform in ("facebook", "whatsapp") else ""
        inquiry.source_label = {
            "facebook": "Facebook", "whatsapp": "WhatsApp",
            "manual": "يدوي",
        }.get(platform, "مصدر آخر" if raw else "—")
        inquiry.source_branch_id = None
        inquiry.source_branch_name = None
        inquiry.source_branch_address = None
        if len(parts) == 3 and parts[1].strip() and parts[2].strip() and ":" not in parts[2]:
            key = (inquiry.laboratory_id, platform, parts[2].strip())
            inquiry.source_branch_id = source_catalog["mapping"].get(key)
            inquiry.source_branch_name = source_catalog["names"].get(inquiry.source_branch_id)
            inquiry.source_branch_address = source_catalog["addresses"].get(inquiry.source_branch_id)
        return inquiry

    @staticmethod
    def _filtered_query(search=None, status=None, platform=None, branch_id=None,
                        source_catalog=None):
        """Apply filters to all database rows before pagination or aggregation."""
        query = Inquiry.query
        if search:
            query = query.filter(db.or_(
                Inquiry.phone_number.ilike(f"%{search}%"),
                Inquiry.comes_from.ilike(f"%{search}%"),
                Inquiry.services_mentioned.ilike(f"%{search}%"),
            ))

        if status:
            try:
                query = query.filter(Inquiry.status == (
                    status if isinstance(status, Status) else Status(status)
                ))
            except ValueError:
                pass

        # MySQL: source format is platform:sender_id:page_id.
        # Match complete source fields rather than partial substrings.
        source_platform = func.lower(func.trim(func.substring_index(Inquiry.comes_from, ":", 1)))
        if platform:
            query = query.filter(source_platform == platform)

        if branch_id is not None:
            if source_catalog is None:
                source_catalog = InquiryService.get_source_catalog()
            source_page = func.trim(func.substring_index(Inquiry.comes_from, ":", -1))
            source_sender = func.trim(func.substring_index(
                func.substring_index(Inquiry.comes_from, ":", 2), ":", -1
            ))
            colon_count = func.length(Inquiry.comes_from) - func.length(
                func.replace(Inquiry.comes_from, ":", "")
            )
            matches = [
                and_(
                    Inquiry.laboratory_id == lab_id,
                    source_platform == channel,
                    source_page == page_id,
                )
                for (lab_id, channel, page_id), mapped_branch in source_catalog["mapping"].items()
                if mapped_branch == branch_id and (not platform or channel == platform)
            ]
            if not matches:
                return query.filter(false())
            query = query.filter(
                colon_count == 2,
                source_sender != "",
                db.or_(*matches),
            )
        return query

    def get_all_inquiries(self, page=1, per_page=10, search=None, status=None,
                          platform=None, branch_id=None, source_catalog=None):
        """Fetch the filtered page. Existing callers need not pass new filters."""
        try:
            query = self._filtered_query(search, status, platform, branch_id, source_catalog)
            query = query.order_by(Inquiry.created_at.desc(), Inquiry.id.desc())
            pagination = query.paginate(page=page, per_page=per_page, error_out=False)
            return pagination, "تم العثور على الاستفسارات"
        except Exception:
            logger.exception("[InquiryService.get_all_inquiries] Query failed")
            return None, "حدث خطأ أثناء جلب الاستفسارات"

    def get_inquiry(self, inquiry_id=None):
        """
        Fetch an inquiry by ID or instance context. Returns an InquiryResult.

        Resolves target ID from the argument or self.inquiry_id, prefers the
        cached instance when it matches, and syncs the instance cache on a
        successful DB lookup.
        """
        target_id = inquiry_id or self.inquiry_id
        if not target_id and self._inquiry:
            return InquiryResult(True, self._inquiry, "تم العثور على الاستفسار")
        if not target_id:
            return InquiryResult(False, None, "الاستفسار غير موجود")

        if self._inquiry and self._inquiry.id == target_id:
            return InquiryResult(True, self._inquiry, "تم العثور على الاستفسار")

        inquiry = db.session.get(Inquiry, target_id)
        if not inquiry:
            return InquiryResult(False, None, "الاستفسار غير موجود")
        if target_id == self.inquiry_id or self.inquiry_id is None:
            self._inquiry = inquiry
            self.inquiry_id = inquiry.id
        return InquiryResult(True, inquiry, "تم العثور على الاستفسار")

    def get_inquiry_by_id(self, inquiry_id=None):
        """Backward-compatible alias for get_inquiry()."""
        return self.get_inquiry(inquiry_id=inquiry_id)

    def get_pending_count(self):
        """Count inquiries currently in PENDING status."""
        try:
            return Inquiry.query.filter_by(status=Status.PENDING).count()
        except Exception:
            logger.exception("[InquiryService.get_pending_count] Error")
            return 0

    # ── stats ─────────────────────────────────────────────────────────────────

    def get_stats(self, search=None, platform=None, branch_id=None, source_catalog=None):
        """Cards respect source/branch/search, independently of the selected status."""
        try:
            query = self._filtered_query(
                search=search, platform=platform, branch_id=branch_id,
                source_catalog=source_catalog,
            )
            total = query.count()
            pending = query.filter(Inquiry.status == Status.PENDING).count()
            reviewed = query.filter(Inquiry.status == Status.REVIEWED).count()
            avg_conf = query.with_entities(func.avg(Inquiry.confidence_score)).scalar()
            return {
                "total": total,
                "pending": pending,
                "reviewed": reviewed,
                "done": reviewed,
                "confirmed": reviewed,
                "avg_conf": round((avg_conf or 0) * 100, 1),
            }
        except Exception:
            logger.exception("[InquiryService.get_stats] Error")
            return {"total": 0, "pending": 0, "reviewed": 0, "done": 0,
                    "confirmed": 0, "avg_conf": 0.0}

    # ── write ─────────────────────────────────────────────────────────────────

    def save_inquiry(
        self,
        laboratory_id: int,
        phone_number: str,
        comes_from: str,
        prescription_img: str = None,
        ocr_extracted_text: str = None,
        confidence_score: float = None,
        services_mentioned: str = None,
        status: Status = Status.PENDING,
    ):
        """Persist a new prescription inquiry with OCR metadata. Returns an InquiryResult."""
        try:
            inquiry = Inquiry(
                laboratory_id=laboratory_id,
                phone_number=phone_number,
                comes_from=comes_from,
                prescription_img=prescription_img,
                ocr_extracted_text=ocr_extracted_text,
                confidence_score=confidence_score,
                services_mentioned=services_mentioned,
                status=status if isinstance(status, Status) else Status(status),
                created_at=datetime.now(timezone.utc),
            )
            db.session.add(inquiry)
            db.session.commit()
            self._inquiry = inquiry
            self.inquiry_id = inquiry.id
            return InquiryResult(True, inquiry, "تم حفظ الاستفسار بنجاح")
        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService.save_inquiry] Error")
            return InquiryResult(False, None, "حدث خطأ أثناء حفظ الاستفسار")

    def update_status(self, new_status: str, inquiry_id=None):
        """Update an inquiry's status from a status-string. Returns an InquiryResult."""
        target_id = inquiry_id or self.inquiry_id
        inquiry = None
        if self._inquiry and (not target_id or self._inquiry.id == target_id):
            inquiry = self._inquiry
        elif target_id:
            inquiry = db.session.get(Inquiry, target_id)

        if not inquiry:
            return InquiryResult(False, None, "الاستفسار غير موجود")
        try:
            inquiry.status = new_status if isinstance(new_status, Status) else Status(new_status)
            db.session.commit()
            self._inquiry = inquiry
            self.inquiry_id = inquiry.id
            return InquiryResult(True, inquiry, "تم تحديث الحالة بنجاح")
        except ValueError:
            return InquiryResult(False, None, "حالة غير صحيحة")
        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService.update_status] Error")
            return InquiryResult(False, None, "حدث خطأ أثناء تحديث الحالة")

    def _build_prescription_reply(self, services):
        """
        Build the doctor's confirmation reply text and a comma-separated
        services list. Computes the total price across all selected services.
        """
        message_lines = [
            "📋 تمت مراجعة الروشتة الخاصة بك من قبل الطبيب.",
            "التحاليل المطلوبة:",
            ""
        ]

        total_price = 0.0
        service_names = []

        for s in services:
            service_names.append(s.name)
            total_price += float(s.price or 0)

            message_lines.extend([
                f"▫️ {s.name}",
                f"   • السعر: {s.price} ج.م",
                f"   • العينة: {s.sample_type or 'غير محددة'}",
                f"   • النتيجة خلال: {s.duration if s.duration is not None else 'غير محددة'}",
                f"   • التعليمات: {s.patient_instructions or 'لا توجد تعليمات'}",
                ""
            ])

        message_lines.append(f"💰 الإجمالي: {total_price:g} ج.م")

        message_lines.append('لتأكيد الحجز، ابعتلي كلمة "تأكيد" وهنكمل معاك خطوات الحجز 👍')

        return "\n".join(message_lines), ", ".join(service_names)

    def _resolve_inquiry_and_services(self, inquiry_id, selected_service_ids):
        """Validate and retrieve the target inquiry and requested lab services."""
        result = self.get_inquiry(inquiry_id)
        if not result.success:
            return None, None, result.message

        try:
            requested_ids = list(dict.fromkeys(int(item) for item in selected_service_ids))
        except (TypeError, ValueError):
            return None, None, "الخدمات المحددة غير صالحة."

        if not requested_ids or any(item <= 0 for item in requested_ids):
            return None, None, "الخدمات المحددة غير صالحة."

        selected_services = list(TestsService.get_services_by_ids(requested_ids) or [])
        if {service.id for service in selected_services} != set(requested_ids):
            return None, None, "بعض التحاليل المحددة غير موجودة."

        if any(service.laboratory_id != result.inquiry.laboratory_id for service in selected_services):
            return None, None, "التحاليل المحددة لا تتبع المعمل الخاص بالاستفسار."

        return result.inquiry, selected_services, None

    @staticmethod
    def _extract_sent_message_id(result):
        """Read the external ID from a normalized handler response or common response shapes."""
        if isinstance(result, str):
            return result.strip() or None

        if not isinstance(result, dict):
            return None

        if result.get("success") is False or result.get("error"):
            return None

        message_id = result.get("message_id") or result.get("id")
        if isinstance(message_id, dict):
            message_id = message_id.get("_serialized")

        if isinstance(message_id, (str, int)) and not isinstance(message_id, bool):
            return str(message_id).strip() or None
        return None

    def _dispatch_to_channel(self, comes_from: str, reply_text: str, laboratory_id=None):
        """Send the doctor's reply and record accepted outbound messages as human replies."""
        try:
            platform, sender_id, page_id = (comes_from or "").split(":", 2)
        except ValueError:
            return False, "تم حفظ المراجعة، لكن لا يوجد مصدر محدد لإرسال الرد."

        platform = platform.strip().lower()
        sender_id, page_id = sender_id.strip(), page_id.strip()
        if not sender_id or not page_id:
            return False, "تم حفظ المراجعة، لكن بيانات المحادثة غير مكتملة."

        try:
            from platforms.facebook.handler import FacebookHandler
            from platforms.waha.handler import WahaHandler
            from services.messaging. message_services import MessageService

            platform_map = {"facebook": FacebookHandler, "whatsapp": WahaHandler}
            if platform not in platform_map:
                return False, "تم حفظ المراجعة، لكن قناة الإرسال غير مدعومة."

            platform_row = PlatformService.get_platform_by_name(platform)
            if not platform_row:
                return False, "منصة غير معروفة في قاعدة البيانات."

            page = PageService.get_page_by_page_and_platform(
                page_id=page_id, platform_id=platform_row.id
            )
            if not page or (laboratory_id is not None and page.laboratory_id != laboratory_id):
                return False, "الصفحة المرتبطة بهذا الاستفسار غير صالحة."

            client_service = ClientService(
                platform_id=platform_row.id, page_id=page_id, sender_id=sender_id
            )
            client_service.get_or_create_client()
            message_service = MessageService(
                platform_id=platform_row.id, page_id=page_id, sender_id=sender_id
            )
            handler = platform_map[platform](page)

        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService._dispatch_to_channel] Channel preparation failed")
            return False, "تم حفظ المراجعة، لكن تعذر تجهيز قناة الإرسال."

        try:
            send_result = handler.send(sender_id, reply_text)
            message_id = self._extract_sent_message_id(send_result)
        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService._dispatch_to_channel] Send failed or outcome unknown")
            return False, "تم حفظ المراجعة، لكن تعذر تأكيد إرسال الرد. تحقق من المحادثة قبل إعادة الإرسال."

        if not message_id:
            return False, "تم حفظ المراجعة، لكن لم يتم الحصول على معرف الرسالة. تحقق من المحادثة قبل إعادة الإرسال."

        try:
            _, created = message_service.save_message(
                sender_type="human",
                content=reply_text,
                message_id=message_id,
                message_type="text",
                delivery_status="sent",
            )
            # Do not duplicate the memory on a replay. The outbound handler
            # must reconcile webhook echoes with the original sender type.
            if created:
                client_service.save_chat_exchange(
                    user_message="[SYSTEM] الطبيب راجع الروشتة وأكد التحاليل.",
                    bot_reply=reply_text,
                    sender_type="human",
                )
        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService._dispatch_to_channel] Sent message persistence failed")
            return False, "تم قبول إرسال الرد، لكن حدث خطأ أثناء تسجيله داخلياً. لا تعِد الإرسال قبل التحقق."

        return True, "تم تأكيد الروشتة وإرسال الرد للمستخدم."

    def confirm_and_reply(self, selected_service_ids, inquiry_id=None):
        """Confirm selected services and send the full-price reply via the origin channel."""
        target_id = inquiry_id if inquiry_id is not None else self.inquiry_id
        try:
            inquiry, selected_services, error = self._resolve_inquiry_and_services(
                target_id, selected_service_ids
            )
            if error:
                return False, error

            reply_text, services_mentioned = self._build_prescription_reply(selected_services)
            if len(services_mentioned) > 500:
                return False, "أسماء التحاليل المحددة تتجاوز الحد المسموح للتخزين."

            comes_from = inquiry.comes_from
            laboratory_id = inquiry.laboratory_id
            inquiry.services_mentioned = services_mentioned
            inquiry.status = Status.REVIEWED
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.exception("[InquiryService.confirm_and_reply] Review save failed")
            return False, "حدث خطأ أثناء حفظ المراجعة، لم يتم إرسال أي رسالة."

        return self._dispatch_to_channel(comes_from, reply_text, laboratory_id=laboratory_id)

    @staticmethod
    def get_pending_inquiries_count() -> int:
        """Fetch total count of pending prescription inquiries."""
        try:
            return Inquiry.query.filter(Inquiry.status == Status.PENDING).count()
        except Exception:
            logger.exception("[InquiryService.get_pending_inquiries_count] Error")
            return 0
