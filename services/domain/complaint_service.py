import logging

from dataclasses import dataclass
from io import BytesIO
from typing import Optional

import openpyxl

from models.models import Complaint, Status, db
from utils.excel_utils import format_excel_sheet


logger = logging.getLogger(__name__)


@dataclass
class ComplaintSaveResult:
    success: bool
    complaint: Optional[Complaint] = None
    message: str = ""


class ComplaintService:

    def __init__(self, complaint_id=None, complaint=None):

        self.complaint_id = complaint_id
        self._complaint = complaint

        if complaint is not None:
            self.complaint_id = complaint.id

    @property
    def complaint(self):
        """Lazily load the complaint."""

        if (
            self._complaint is None
            and self.complaint_id is not None
        ):
            self._complaint = db.session.get(
                Complaint,
                self.complaint_id
            )

        return self._complaint

    # ==================================================
    # GET ALL COMPLAINTS
    # ==================================================

    def get_all_complaints(
        self,
        page=1,
        per_page=10,
        search=None,
        status=None
    ):

        query = Complaint.query

        if search:
            query = query.filter(
                db.or_(
                    Complaint.phone_number.ilike(
                        f"%{search}%"
                    ),
                    Complaint.complaint_text.ilike(
                        f"%{search}%"
                    )
                )
            )

        if status:
            try:

                resolved_status = (
                    status
                    if isinstance(status, Status)
                    else Status(status)
                )

                query = query.filter(
                    Complaint.status == resolved_status
                )

            except ValueError:
                pass

        query = query.order_by(
            Complaint.created_at.desc(),
            Complaint.id.desc()
        )

        pagination = query.paginate(
            page=page,
            per_page=per_page,
            error_out=False
        )

        return pagination, "تم العثور على الشكاوى"

    # ==================================================
    # UPDATE COMPLAINT STATUS
    # ==================================================

    def update_complaint_status(
        self,
        new_status: Status,
        complaint_id=None
    ):

        # Support legacy reversed arguments
        if (
            isinstance(new_status, int)
            or isinstance(complaint_id, Status)
        ):
            actual_complaint_id = new_status
            actual_status = complaint_id

        else:
            actual_complaint_id = (
                complaint_id
                if complaint_id is not None
                else self.complaint_id
            )

            actual_status = new_status

        # Validate status
        try:

            actual_status = (
                actual_status
                if isinstance(actual_status, Status)
                else Status(actual_status)
            )

        except (ValueError, TypeError):

            return None, "حالة الشكوى غير صحيحة"

        try:

            if actual_complaint_id == self.complaint_id:
                complaint = self.complaint

            else:
                complaint = db.session.get(
                    Complaint,
                    actual_complaint_id
                )

            if not complaint:
                return None, "الشكوى غير موجودة"

            complaint.status = actual_status

            db.session.commit()

            self._complaint = complaint
            self.complaint_id = complaint.id

            return complaint, "تم تحديث الحالة"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[ComplaintService.update_complaint_status] failed"
            )

            return None, "حدث خطأ أثناء تحديث الحالة"

    # ==================================================
    # SAVE COMPLAINT
    # ==================================================

    def save_complaint(
        self,
        phone_number: str,
        complaint_text: str,
        comes_from: str = "unknown"
    ) -> ComplaintSaveResult:

        phone_number = (phone_number or "").strip()
        complaint_text = (complaint_text or "").strip()

        if not phone_number or len(phone_number) > 20:

            return ComplaintSaveResult(
                success=False,
                message="رقم الهاتف غير صحيح"
            )

        if not complaint_text:

            return ComplaintSaveResult(
                success=False,
                message="نص الشكوى مطلوب"
            )

        try:

            complaint = Complaint(
                phone_number=phone_number,
                complaint_text=complaint_text,
                comes_from=comes_from,
                status=Status.PENDING
            )

            db.session.add(complaint)
            db.session.commit()

            self._complaint = complaint
            self.complaint_id = complaint.id

            return ComplaintSaveResult(
                success=True,
                complaint=complaint,
                message=(
                    f"تم تسجيل شكواك بنجاح\n"
                    f"رقم هاتفك: {phone_number}\n"
                    f"سيتواصل معك فريقنا في أقرب وقت ممكن."
                )
            )

        except Exception:

            db.session.rollback()

            logger.exception(
                "[ComplaintService.save_complaint] failed"
            )

            return ComplaintSaveResult(
                success=False,
                message=(
                    "حدث خطأ أثناء حفظ الشكوى، "
                    "حاول مرة أخرى."
                )
            )

    # ==================================================
    # EXPORT TO EXCEL
    # ==================================================

    def export_to_excel(self, search=None, status=None):

        pagination, _ = self.get_all_complaints(
            page=1,
            per_page=99999,
            search=search,
            status=status
        )

        wb = openpyxl.Workbook()
        ws = wb.active

        headers = [
            "رقم الهاتف",
            "الشكوى",
            "تاريخ الإنشاء",
            "المنصة",
            "الحالة"
        ]

        rows = []

        for complaint in pagination.items:

            rows.append([
                complaint.phone_number,
                complaint.complaint_text,

                complaint.created_at.strftime(
                    "%Y-%m-%d %H:%M"
                ) if complaint.created_at else "",

                complaint.comes_from or "غير محدد",

                complaint.status.value
                if complaint.status
                else Status.PENDING.value
            ])

        format_excel_sheet(
            ws,
            title="سجل الشكاوى",
            headers=headers,
            rows=rows,
            status_col_idx=5
        )

        output = BytesIO()

        wb.save(output)

        output.seek(0)

        return output