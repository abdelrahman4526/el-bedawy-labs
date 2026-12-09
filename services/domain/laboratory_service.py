import logging

from sqlalchemy.exc import IntegrityError

from models.models import Lab, Page, db


logger = logging.getLogger(__name__)


class LaboratoryService:

    def __init__(self, lab_id=None, lab=None):

        self.lab_id = lab_id
        self._lab = lab

        if lab is not None:
            self.lab_id = lab.id

    @property
    def lab(self):

        if self._lab is None and self.lab_id is not None:
            self._lab = db.session.get(Lab, self.lab_id)

        return self._lab

    # ==================================================
    # CREATE LABORATORY
    # ==================================================

    def create_laboratory(self, name, info):

        name = (name or "").strip()
        info = (info or "").strip()

        if not name or len(name) > 100:
            return None, "اسم المعمل غير صحيح"

        if not info or len(info) > 200:
            return None, "بيانات المعمل غير صحيحة"

        try:

            existing_lab = Lab.query.filter_by(
                name=name
            ).first()

            if existing_lab:
                return None, "Laboratory already exists"

            new_lab = Lab(
                name=name,
                info=info
            )

            db.session.add(new_lab)
            db.session.commit()

            self._lab = new_lab
            self.lab_id = new_lab.id

            return new_lab, "Laboratory created successfully"

        except IntegrityError:

            db.session.rollback()

            return None, "Laboratory data conflict"

        except Exception:

            db.session.rollback()
            logger.exception("Failed to create laboratory")

            return None, "An unexpected error occurred while creating the laboratory"

    # ==================================================
    # GET LABORATORY
    # ==================================================

    def get_laboratory(self, lab_id=None):

        target_id = (
            lab_id
            if lab_id is not None
            else self.lab_id
        )

        if target_id is None:
            return None, "Laboratory not found"

        if self._lab is not None and self._lab.id == target_id:
            return self._lab, "Laboratory retrieved successfully"

        try:

            lab = db.session.get(Lab, target_id)

            if not lab:
                return None, "Laboratory not found"

            if target_id == self.lab_id or self.lab_id is None:

                self._lab = lab
                self.lab_id = lab.id

            return lab, "Laboratory retrieved successfully"

        except Exception:

            logger.exception(
                "Failed to retrieve laboratory %s",
                target_id
            )

            return None, "An unexpected error occurred while retrieving the laboratory"

    # ==================================================
    # GET ALL LABORATORIES
    # ==================================================

    def get_all_laboratories(self):

        try:

            labs = Lab.query.all()

            return labs, "All laboratories retrieved successfully"

        except Exception:

            logger.exception("Failed to retrieve laboratories")

            return None, "An unexpected error occurred while retrieving laboratories"

    # ==================================================
    # UPDATE LABORATORY
    # ==================================================

    def update_laboratory(
        self,
        name=None,
        info=None,
        lab_id=None
    ):

        try:

            lab, message = self.get_laboratory(lab_id)

            if not lab:
                return None, message

            new_name = name.strip() if name is not None else None
            new_info = info.strip() if info is not None else None

            if new_name is not None:

                if not new_name or len(new_name) > 100:
                    return None, "اسم المعمل غير صحيح"

                duplicate = Lab.query.filter(
                    Lab.name == new_name,
                    Lab.id != lab.id
                ).first()

                if duplicate:
                    return None, "Laboratory already exists"

            if new_info is not None:

                if not new_info or len(new_info) > 200:
                    return None, "بيانات المعمل غير صحيحة"

            if new_name is not None:
                lab.name = new_name

            if new_info is not None:
                lab.info = new_info

            db.session.commit()

            self._lab = lab
            self.lab_id = lab.id

            return lab, "Laboratory updated successfully"

        except IntegrityError:

            db.session.rollback()

            return None, "Laboratory data conflict"

        except Exception:

            db.session.rollback()
            logger.exception("Failed to update laboratory")

            return None, "An unexpected error occurred while updating the laboratory"

    # ==================================================
    # GET CURRENT LABORATORY ID
    # ==================================================

    def get_current_laboratory_id(self):

        if self.lab_id is not None:
            return self.lab_id

        lab = Lab.query.order_by(
            Lab.id.asc()
        ).first()

        if lab:

            self.lab_id = lab.id
            self._lab = lab

            return lab.id

        return None

    # ==================================================
    # GET FIRST LABORATORY
    # ==================================================

    @staticmethod
    def get_first_laboratory():

        try:

            return Lab.query.order_by(
                Lab.id.asc()
            ).first()

        except Exception:

            logger.exception(
                "Failed to fetch the first laboratory"
            )

            return None

    # ==================================================
    # GET LABORATORIES ORDERED BY NAME
    # ==================================================

    @staticmethod
    def get_laboratories_ordered_by_name():

        try:

            return Lab.query.order_by(
                Lab.name.asc()
            ).all()

        except Exception:

            logger.exception(
                "Failed to fetch laboratories ordered by name"
            )

            return []

    # ==================================================
    # GET CURRENT LAB INFO FOR AI
    # ==================================================

    @staticmethod
    def get_current_lab_info():

        try:

            lab = Lab.query.order_by(
                Lab.id.asc()
            ).first()

            if not lab:

                return (
                    "غير محدد",
                    "غير محدد",
                    "لا توجد معلومات مسجلة عن المعمل"
                )

            addresses = [
                branch.address
                for branch in lab.branches
                if branch.address
            ]

            locations = "\n".join(addresses)

            return (
                lab.name,
                locations or "غير محدد",
                lab.info or "غير محدد"
            )

        except Exception:

            logger.exception(
                "[LaboratoryService.get_current_lab_info] failed"
            )

            return (
                "غير محدد",
                "غير محدد",
                "تعذر جلب معلومات المعمل"
            )

    # ==================================================
    # GET LABORATORY AND BRANCH CONTEXT FOR AI
    # ==================================================

    @staticmethod
    def get_lab_context(platform_id, page_id):
        """Return branch information scoped to the current conversation."""

        empty_context = {
            "name": None,
            "description": None,
            "current_branch": None,
            "branches": [],
        }

        if platform_id is None or not page_id:
            return empty_context

        page = Page.query.filter_by(
            platform_id=platform_id,
            page_id=page_id,
        ).first()

        if page is None or page.laboratory is None:
            return empty_context

        lab = page.laboratory

        branches = [
            {
                "branch_id": branch.id,
                "address": branch.address,
                "phone": branch.phone,
                "working_hours": branch.working_hours,
                "whatsapp_number": branch.whatsapp_number,
            }
            for branch in sorted(lab.branches, key=lambda branch: branch.id)
        ]

        current_branch = next(
            (branch for branch in branches
             if branch["branch_id"] == page.branch_id),
            None,
        )

        return {
            "name": lab.name,
            "description": lab.info,
            "current_branch": current_branch,
            "branches": branches,
        }
