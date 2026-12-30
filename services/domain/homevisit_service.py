import logging

from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from io import BytesIO
from typing import Optional
from urllib.parse import urlsplit

import openpyxl

from sqlalchemy.exc import IntegrityError

from models.models import Homevisit, Status, db
from services.domain.ticket_service import generate_booking_img
from utils.text_utils import make_reference_id
from utils.excel_utils import format_excel_sheet


logger = logging.getLogger(__name__)

_UNSET = object()


def normalize_age(value):
    """Accept the supplied age as text, including days, months and years."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("سن المريض لازم يكون نصًا مع الوحدة")
    value = value.strip()
    if not value:
        return None
    if value.casefold() in {"unknown", "not provided", "none", "null", "n/a", "غير معروف", "غير محدد", "لم يحدد", "مش عارف", "—", "-"}:
        return None
    if len(value) > 50 or any(ord(c) < 32 for c in value):
        raise ValueError("سن المريض غير صحيح")
    return value


def normalize_location_url(value):
    if value is None or not value.strip():
        return None
    value = value.strip()
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password
                or any(c.isspace() or ord(c) < 32 for c in value)
                or len(value) > 4096):
            raise ValueError
    except ValueError:
        raise ValueError("رابط الموقع غير صحيح")
    return value


@dataclass
class HomevisitSaveResult:
    reference_id: str
    image_bytes: bytes
    homevisit_id: int


@dataclass
class HomevisitResult:
    success: bool
    homevisit: Optional[Homevisit] = None
    message: str = ""


class HomevisitService:

    def __init__(
        self,
        homevisit_id=None,
        reference_id=None,
        homevisit=None
    ):

        self.homevisit_id = homevisit_id
        self.reference_id = reference_id
        self._homevisit = homevisit

        if homevisit is not None:
            self.homevisit_id = homevisit.id
            self.reference_id = homevisit.reference_id

    @property
    def homevisit(self):

        if self._homevisit is None:

            if self.homevisit_id is not None:
                self._homevisit = db.session.get(
                    Homevisit,
                    self.homevisit_id
                )

            elif self.reference_id is not None:
                self._homevisit = Homevisit.query.filter_by(
                    reference_id=self.reference_id
                ).first()

        return self._homevisit

    # ==================================================
    # DISPLAY HOMEVISITS
    # ==================================================

    def display_homevisits(
        self,
        page=1,
        per_page=10,
        search=None,
        status=None,
        date_from=None,
        date_to=None,
        branch_id=None,
        recent_only=True
    ):

        query = Homevisit.query

        # Default 30-day window
        if (
            recent_only
            and not date_from
            and not date_to
            and not search
        ):
            before_30_days = (
                datetime.now(timezone.utc)
                - timedelta(days=30)
            )

            query = query.filter(
                Homevisit.booking_time >= before_30_days
            )

        # Search
        if search:
            query = query.filter(
                db.or_(
                    Homevisit.name.ilike(f"%{search}%"),
                    Homevisit.phone_number.ilike(f"%{search}%"),
                    Homevisit.reference_id.ilike(f"%{search}%")
                )
            )

        # Status filter
        if status:
            try:

                resolved_status = (
                    status
                    if isinstance(status, Status)
                    else Status(status)
                )

                query = query.filter(
                    Homevisit.status == resolved_status
                )

            except ValueError:
                pass

        # Date filters
        if date_from:
            query = query.filter(
                Homevisit.date >= date_from
            )

        if date_to:
            query = query.filter(
                Homevisit.date <= date_to
            )

        # Branch filter
        if branch_id:
            try:
                query = query.filter(
                    Homevisit.branch_id == int(branch_id)
                )

            except (TypeError, ValueError):
                pass

        pagination = query.order_by(
            Homevisit.booking_time.desc(),
            Homevisit.id.desc()
        ).paginate(
            page=page,
            per_page=per_page,
            error_out=False
        )

        return pagination, "تم العثور على الحجوزات"

    # ==================================================
    # GET ALL HOMEVISITS (LEGACY)
    # ==================================================

    @staticmethod
    def get_all_homevisits(
        page=1,
        per_page=10,
        search=None,
        status=None,
        branch_id=None
    ):

        return HomevisitService().display_homevisits(
            page=page,
            per_page=per_page,
            search=search,
            status=status,
            branch_id=branch_id,
            recent_only=False
        )

    # ==================================================
    # GET HOMEVISIT BY ID
    # ==================================================

    @staticmethod
    def get_homevisit_by_id(homevisit_id):

        homevisit = db.session.get(Homevisit, homevisit_id)

        if not homevisit:
            return None, "الحجز غير موجود"

        return homevisit, "تم العثور على الحجز"

    # ==================================================
    # GET HOMEVISIT BY REFERENCE
    # ==================================================

    @staticmethod
    def get_homevisit_by_ref(reference_id: str):

        if not reference_id:
            return None

        try:

            return Homevisit.query.filter_by(
                reference_id=reference_id
            ).first()

        except Exception:

            logger.exception(
                "[HomevisitService.get_homevisit_by_ref] failed"
            )

            return None

    @staticmethod
    def get_homevisit_by_reference(reference_id):

        homevisit = HomevisitService.get_homevisit_by_ref(
            reference_id
        )

        if not homevisit:
            return None, "الحجز غير موجود"

        return homevisit, "تم العثور على الحجز"

    # ==================================================
    # INTERNAL SAVE METHOD
    # ==================================================

    def _persist_homevisit(
        self,
        name,
        phone,
        date=None,
        details=None,
        comes_from=None,
        time=None,
        address=None,
        branch_id=None,
        generate_image=False,
        location_url=None,
        age=None
    ):

        name = (name or "").strip()
        phone = (phone or "").strip()
        address = (address or "").strip()
        location_url = normalize_location_url(location_url)
        age = normalize_age(age)
        if not age:
            raise ValueError("برجاء إدخال سن المريض")

        if not name or len(name) > 120:
            raise ValueError("اسم المريض غير صحيح")

        if not phone or len(phone) > 50:
            raise ValueError("رقم الهاتف غير صحيح")

        if not address or len(address) > 255:
            raise ValueError("العنوان غير صحيح")

        branch_id = (
            int(branch_id)
            if branch_id not in (None, "")
            else None
        )

        # Retry only reference ID collisions
        for _ in range(3):

            reference_id = make_reference_id()

            try:

                existing = Homevisit.query.filter_by(
                    reference_id=reference_id
                ).first()

                if existing:
                    db.session.rollback()
                    continue

                homevisit = Homevisit(
                    name=name,
                    age=age,
                    phone_number=phone,
                    date=date,
                    details=details,
                    comes_from=comes_from,
                    reference_id=reference_id,
                    status=Status.PENDING,
                    booking_time=datetime.now(timezone.utc),
                    time=time,
                    address=address,
                    location_url=location_url,
                    branch_id=branch_id
                )

                db.session.add(homevisit)
                db.session.flush()

                image_bytes = None

                if generate_image:

                    image_bytes = generate_booking_img(
                        name=name,
                        phone=phone,
                        date=date,
                        details=details,
                        reference_id=reference_id,
                        time=time,
                        address=address,
                        age=age
                    )

                db.session.commit()

                self._homevisit = homevisit
                self.homevisit_id = homevisit.id
                self.reference_id = homevisit.reference_id

                return homevisit, image_bytes

            except IntegrityError:

                db.session.rollback()

                existing = Homevisit.query.filter_by(
                    reference_id=reference_id
                ).first()

                if existing:
                    db.session.rollback()
                    continue

                db.session.rollback()

                logger.exception(
                    "[HomevisitService._persist_homevisit] IntegrityError"
                )

                raise

            except Exception:

                db.session.rollback()

                logger.exception(
                    "[HomevisitService._persist_homevisit] failed"
                )

                raise

        raise RuntimeError(
            "Could not generate a unique reference ID"
        )

    # ==================================================
    # SAVE HOMEVISIT (AI AGENT)
    # ==================================================

    def save_homevisit(
        self,
        name: str,
        phone: str,
        date: str,
        details: str,
        comes_from: str,
        time: str,
        address: str,
        branch_id=None,
        location_url=None,
        age=None
    ) -> HomevisitSaveResult:

        homevisit, image_bytes = self._persist_homevisit(
            name=name,
            phone=phone,
            date=date,
            details=details,
            comes_from=comes_from,
            time=time,
            address=address,
            branch_id=branch_id,
            generate_image=True,
            location_url=location_url,
            age=age
        )

        return HomevisitSaveResult(
            reference_id=homevisit.reference_id,
            image_bytes=image_bytes,
            homevisit_id=homevisit.id
        )

    # ==================================================
    # CREATE HOMEVISIT (WITHOUT CONFIRMATION IMAGE)
    # ==================================================

    @staticmethod
    def create_homevisit(
        name,
        phone_number,
        date=None,
        details=None,
        comes_from=None,
        address=None,
        time=None,
        branch_id=None,
        location_url=None,
        age=None
    ):

        try:

            homevisit, _ = HomevisitService()._persist_homevisit(
                name=name,
                phone=phone_number,
                date=date,
                details=details,
                comes_from=comes_from,
                address=address,
                time=time,
                location_url=location_url,
                age=age,
                branch_id=branch_id
            )

            return HomevisitResult(
                success=True,
                homevisit=homevisit,
                message="تم إنشاء الحجز بنجاح"
            )

        except ValueError as e:

            return HomevisitResult(
                success=False,
                message=str(e)
            )

        except Exception:

            logger.exception(
                "[HomevisitService.create_homevisit] failed"
            )

            return HomevisitResult(
                success=False,
                message="حدث خطأ أثناء إنشاء الحجز"
            )

    # ==================================================
    # UPDATE HOMEVISIT
    # ==================================================

    @staticmethod
    def update_homevisit(
        homevisit_id,
        name=None,
        phone_number=None,
        date=None,
        details=None,
        address=None,
        time=None,
        branch_id=_UNSET,
        location_url=_UNSET,
        age=_UNSET
    ):

        try:

            homevisit = db.session.get(Homevisit, homevisit_id)

            if not homevisit:
                return HomevisitResult(
                    False,
                    None,
                    "الحجز غير موجود"
                )

            updates = {
                "name": name,
                "phone_number": phone_number,
                "date": date,
                "details": details,
                "address": address,
                "time": time
            }

            # Validate required fields before updating
            for field, max_length in (
                ("name", 120),
                ("phone_number", 50),
                ("address", 255)
            ):
                value = updates[field]

                if value is not None:
                    value = value.strip()

                    if not value or len(value) > max_length:
                        return HomevisitResult(
                            False,
                            None,
                            f"قيمة غير صحيحة: {field}"
                        )

                    updates[field] = value

            if age is not _UNSET:
                normalized_age = normalize_age(age)
                if not normalized_age:
                    raise ValueError("برجاء إدخال سن المريض")
                homevisit.age = normalized_age

            if location_url is not _UNSET:
                homevisit.location_url = normalize_location_url(location_url)

            # Update provided fields
            for field, value in updates.items():

                if value is not None:
                    setattr(homevisit, field, value)

            # Update or remove the branch
            if branch_id is not _UNSET:

                homevisit.branch_id = (
                    int(branch_id)
                    if branch_id not in (None, "")
                    else None
                )

            # Reset status after editing
            homevisit.status = Status.PENDING

            db.session.commit()

            return HomevisitResult(
                True,
                homevisit,
                "تم تحديث الحجز بنجاح"
            )

        except ValueError as e:
            db.session.rollback()
            return HomevisitResult(False, None, str(e))

        except Exception:

            db.session.rollback()

            logger.exception(
                "[HomevisitService.update_homevisit] failed"
            )

            return HomevisitResult(
                False,
                None,
                "حدث خطأ أثناء تحديث الحجز"
            )

    # ==================================================
    # UPDATE HOMEVISIT STATUS
    # ==================================================

    def update_homevisit_status(
        self,
        new_status: Status,
        homevisit_id=None
    ):

        # Support legacy argument order
        if (
            isinstance(new_status, int)
            or isinstance(homevisit_id, Status)
        ):
            actual_homevisit_id = new_status
            actual_status = homevisit_id

        else:
            actual_homevisit_id = (
                homevisit_id
                if homevisit_id is not None
                else self.homevisit_id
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

            return None, "حالة غير صحيحة"

        try:

            if (
                actual_homevisit_id is None
                or actual_homevisit_id == self.homevisit_id
            ):
                homevisit = self.homevisit

            else:
                homevisit = db.session.get(
                    Homevisit,
                    actual_homevisit_id
                )

            if not homevisit:
                return None, "الحجز غير موجود"

            homevisit.status = actual_status

            db.session.commit()

            self._homevisit = homevisit
            self.homevisit_id = homevisit.id
            self.reference_id = homevisit.reference_id

            return homevisit, "تم تحديث الحالة"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[HomevisitService.update_homevisit_status] failed"
            )

            return None, "حدث خطأ أثناء تحديث الحالة"

    # ==================================================
    # UPDATE STATUS (LEGACY)
    # ==================================================

    @staticmethod
    def update_status(homevisit_id, new_status):

        homevisit, message = HomevisitService(
            homevisit_id=homevisit_id
        ).update_homevisit_status(new_status)

        return HomevisitResult(
            success=homevisit is not None,
            homevisit=homevisit,
            message=message
        )

    # ==================================================
    # GET LATEST HOMEVISIT
    # ==================================================

    @staticmethod
    def get_latest_homevisit(
        sender_id: str,
        page_id: str = None
    ):

        if not sender_id:
            return None

        query = Homevisit.query.filter(
            Homevisit.comes_from.contains(
                f":{sender_id}:",
                autoescape=True
            )
        )

        if page_id is not None:

            query = query.filter(
                Homevisit.comes_from.endswith(
                    f":{sender_id}:{page_id}",
                    autoescape=True
                )
            )

        return query.order_by(
            Homevisit.booking_time.desc(),
            Homevisit.id.desc()
        ).first()

    # ==================================================
    # DELETE HOMEVISIT
    # ==================================================

    @staticmethod
    def delete_homevisit(homevisit_id):

        try:

            homevisit = db.session.get(
                Homevisit,
                homevisit_id
            )

            if not homevisit:
                return HomevisitResult(
                    False,
                    None,
                    "الحجز غير موجود"
                )

            db.session.delete(homevisit)
            db.session.commit()

            return HomevisitResult(
                True,
                homevisit,
                "تم حذف الحجز بنجاح"
            )

        except Exception:

            db.session.rollback()

            logger.exception(
                "[HomevisitService.delete_homevisit] failed"
            )

            return HomevisitResult(
                False,
                None,
                "حدث خطأ أثناء حذف الحجز"
            )

    # ==================================================
    # EXPORT TO EXCEL
    # ==================================================

    def export_to_excel(
        self,
        search=None,
        status=None,
        date_from=None,
        date_to=None,
        branch_id=None
    ):

        pagination, _ = self.display_homevisits(
            page=1,
            per_page=99999,
            search=search,
            status=status,
            date_from=date_from,
            date_to=date_to,
            branch_id=branch_id
        )

        wb = openpyxl.Workbook()
        ws = wb.active

        headers = [
            "الرقم المرجعي",
            "الاسم",
            "السن",
            "رقم الهاتف",
            "العنوان",
            "رابط الموقع",
            "التفاصيل",
            "تاريخ الزيارة",
            "الوقت",
            "الفرع",
            "المنصة",
            "وقت الإنشاء",
            "الحالة"
        ]

        rows = []

        for homevisit in pagination.items:

            rows.append([
                homevisit.reference_id or f"#{homevisit.id}",
                homevisit.name,
                homevisit.age or "",
                homevisit.phone_number,
                homevisit.address,
                homevisit.location_url or "",
                homevisit.details,
                homevisit.date,
                homevisit.time,

                homevisit.branch.address
                if homevisit.branch
                else "غير محدد",

                homevisit.comes_from or "غير محدد",

                homevisit.booking_time.strftime(
                    "%Y-%m-%d %H:%M"
                ) if homevisit.booking_time else "",

                homevisit.status.value
                if homevisit.status
                else ""
            ])

        format_excel_sheet(
            ws,
            title="الحجوزات المنزلية",
            headers=headers,
            rows=rows,
            status_col_idx=13
        )

        output = BytesIO()

        wb.save(output)

        output.seek(0)

        return output

    # ==================================================
    # TOTAL HOMEVISITS COUNT
    # ==================================================

    @staticmethod
    def get_total_homevisits_count() -> int:

        try:
            return Homevisit.query.count()

        except Exception:

            logger.exception(
                "[HomevisitService.get_total_homevisits_count] failed"
            )

            return 0

    # ==================================================
    # DASHBOARD STATISTICS
    # ==================================================

    @staticmethod
    def get_stats(branch_id=None):

        query = Homevisit.query

        if branch_id is not None:
            query = query.filter(
                Homevisit.branch_id == branch_id
            )

        return {
            "total": query.count(),

            "pending": query.filter_by(
                status=Status.PENDING
            ).count(),

            "reviewed": query.filter_by(
                status=Status.REVIEWED
            ).count(),

            "attended": query.filter_by(
                status=Status.ATTENDED
            ).count(),

            "no_show": query.filter_by(
                status=Status.NO_SHOW
            ).count()
        }
