import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from models.models import Page, Client, Branch, db


logger = logging.getLogger(__name__)


class PageService:

    def __init__(self, platform_id=None, page_id=None, page=None):

        self.platform_id = platform_id
        self.page_id = (
            str(page_id).strip()
            if page_id is not None
            else None
        )

        self._page = page

        if page is not None:
            self.platform_id = page.platform_id
            self.page_id = page.page_id

    @property
    def page(self):
        """Lazily load the page."""

        if (
            self._page is None
            and self.platform_id is not None
            and self.page_id is not None
        ):
            self._page, _ = self.get_page()

        return self._page

    # ==================================================
    # GET ALL PLATFORMS
    # ==================================================

    def get_all_platforms(self):

        try:
            from services.shared.platform_service import PlatformService

            platforms = PlatformService.get_all_platforms_list()

            return platforms, "تم العثور على المنصات"

        except Exception:
            logger.exception(
                "[PageService.get_all_platforms] failed"
            )

            return [], "حدث خطأ أثناء جلب المنصات"

    # ==================================================
    # GET ALL PAGES
    # ==================================================

    def get_all_pages(self, load_clients=False):

        try:
            query = Page.query.options(
                joinedload(Page.platform)
            )

            if load_clients:
                query = query.options(
                    selectinload(Page.clients)
                )

            pages = query.all()

            return pages, "تم العثور على الصفحات"

        except Exception:
            logger.exception(
                "[PageService.get_all_pages] failed"
            )

            return [], "حدث خطأ أثناء جلب الصفحات"

    # ==================================================
    # GET PAGE
    # ==================================================

    def get_page(
        self,
        platform_id=None,
        page_id=None
    ):

        resolved_platform_id = (
            platform_id
            if platform_id is not None
            else self.platform_id
        )

        resolved_page_id = (
            str(page_id).strip()
            if page_id is not None
            else self.page_id
        )

        if (
            resolved_platform_id is None
            or not resolved_page_id
        ):
            return None, "الصفحة غير موجودة"

        if (
            self._page is not None
            and self._page.platform_id == resolved_platform_id
            and self._page.page_id == resolved_page_id
        ):
            return self._page, "تم العثور على الصفحة"

        try:

            page = Page.query.filter_by(
                platform_id=resolved_platform_id,
                page_id=resolved_page_id
            ).first()

            if not page:
                return None, "الصفحة غير موجودة"

            if (
                self._page is None
                or (
                    resolved_platform_id == self.platform_id
                    and resolved_page_id == self.page_id
                )
            ):
                self._page = page
                self.platform_id = page.platform_id
                self.page_id = page.page_id

            return page, "تم العثور على الصفحة"

        except Exception:

            logger.exception(
                "[PageService.get_page] failed"
            )

            return None, "حدث خطأ أثناء جلب الصفحة"

    # ==================================================
    # CREATE PAGE
    # ==================================================

    def create_page(
        self,
        laboratory_id,
        platform_id=None,
        page_id=None,
        token=None,
        branch_id=None
    ):

        resolved_platform_id = (
            platform_id
            if platform_id is not None
            else self.platform_id
        )

        resolved_page_id = (
            str(page_id).strip()
            if page_id is not None
            else self.page_id
        )

        if (
            resolved_platform_id is None
            or not resolved_page_id
        ):
            return None, "بيانات الصفحة غير مكتملة"

        try:

            existing = Page.query.filter_by(
                platform_id=resolved_platform_id,
                page_id=resolved_page_id
            ).first()

            if existing:
                return None, "هذه الصفحة مضافة بالفعل لهذه المنصة"

            # Validate branch
            if branch_id is not None and branch_id != "":

                branch = Branch.query.filter_by(
                    id=branch_id,
                    laboratory_id=laboratory_id
                ).first()

                if not branch:
                    return None, "الفرع غير موجود أو لا يتبع المعمل"

            new_page = Page(
                laboratory_id=laboratory_id,
                platform_id=resolved_platform_id,
                page_id=resolved_page_id,
                token=token.strip() if token else "",
                branch_id=branch_id or None
            )

            db.session.add(new_page)
            db.session.commit()

            self._page = new_page
            self.platform_id = new_page.platform_id
            self.page_id = new_page.page_id

            return new_page, "تم إضافة الصفحة بنجاح"

        except IntegrityError:

            db.session.rollback()

            logger.exception(
                "[PageService.create_page] integrity error"
            )

            return None, "تعذر إضافة الصفحة بسبب تعارض في البيانات"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[PageService.create_page] failed"
            )

            return None, "حدث خطأ أثناء إضافة الصفحة"

    # ==================================================
    # UPDATE PAGE TOKEN
    # ==================================================

    def update_page_token(
        self,
        token=None,
        platform_id=None,
        page_id=None
    ):

        page, message = self.get_page(
            platform_id,
            page_id
        )

        if not page:
            return None, message

        try:

            page.token = token.strip() if token else ""

            db.session.commit()

            self._page = page
            self.platform_id = page.platform_id
            self.page_id = page.page_id

            return page, "تم تحديث الرمز بنجاح"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[PageService.update_page_token] failed"
            )

            return None, "حدث خطأ أثناء تحديث الرمز"

    # ==================================================
    # UPDATE PAGE BRANCH
    # ==================================================

    @staticmethod
    def update_page_branch(
        platform_id,
        page_id,
        branch_id
    ):

        try:

            page = Page.query.filter_by(
                platform_id=platform_id,
                page_id=str(page_id).strip()
            ).first()

            if not page:
                return None, "الصفحة غير موجودة"

            # Validate branch
            if branch_id is not None and branch_id != "":

                branch = Branch.query.filter_by(
                    id=branch_id,
                    laboratory_id=page.laboratory_id
                ).first()

                if not branch:
                    return None, "الفرع غير موجود أو لا يتبع المعمل"

            page.branch_id = branch_id or None

            db.session.commit()

            return page, "تم تحديث الفرع بنجاح"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[PageService.update_page_branch] failed"
            )

            return None, "حدث خطأ أثناء تحديث الفرع"

    # ==================================================
    # DELETE PAGE
    # ==================================================

    def delete_page(
        self,
        platform_id=None,
        page_id=None
    ):

        page, message = self.get_page(
            platform_id,
            page_id
        )

        if not page:
            return None, message

        try:

            # Protect existing conversations
            existing_client = Client.query.filter_by(
                platform_id=page.platform_id,
                page_id=page.page_id
            ).first()

            if existing_client:
                return None, "لا يمكن حذف صفحة تحتوي على عملاء"

            db.session.delete(page)
            db.session.commit()

            if self._page is page:
                self._page = None

            return page, "تم حذف الصفحة بنجاح"

        except Exception:

            db.session.rollback()

            logger.exception(
                "[PageService.delete_page] failed"
            )

            return None, "حدث خطأ أثناء حذف الصفحة"

    # ==================================================
    # GET CLIENTS FOR PAGE
    # ==================================================

    def get_clients_for_page(
        self,
        platform_id=None,
        page_id=None,
        search=None,
        page_num=1,
        per_page=10,
        handover=None,
        unread_only=False
    ):

        from services.messaging.client_services import ClientService

        page, message = self.get_page(
            platform_id,
            page_id
        )

        if not page:
            return None, message

        return ClientService.get_clients_for_page(
            platform_id=page.platform_id,
            page_id=page.page_id,
            search=search,
            page_num=page_num,
            per_page=per_page,
            handover=handover,
            unread_only=unread_only
        )

    # ==================================================
    # GET PAGE BY PAGE ID AND PLATFORM
    # ==================================================

    @staticmethod
    def get_page_by_page_and_platform(
        page_id: str | int,
        platform_id: int
    ):

        if page_id is None or platform_id is None:
            return None

        try:

            return Page.query.filter_by(
                page_id=str(page_id).strip(),
                platform_id=int(platform_id)
            ).first()

        except Exception:

            logger.exception(
                "[PageService.get_page_by_page_and_platform] failed"
            )

            return None