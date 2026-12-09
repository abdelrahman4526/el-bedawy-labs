import logging

from models.models import User, db


logger = logging.getLogger(__name__)


class UserService:

    def __init__(self, user_id=None, user=None):
        self.user_id = user_id
        self._user = user

        if user is not None:
            self.user_id = user.id

    @property
    def user(self):
        if self._user is None and self.user_id is not None:
            self._user = db.session.get(User, self.user_id)

        return self._user

    # ==================================================
    # GET USER
    # ==================================================

    def get_user(self, user_id=None):

        target_id = (
            user_id if user_id is not None else self.user_id
        )

        if target_id is None and self._user is not None:
            return self._user, "تم العثور على المستخدم"

        if target_id is None:
            return None, "المستخدم غير موجود"

        if self._user is not None and self._user.id == target_id:
            return self._user, "تم العثور على المستخدم"

        try:
            user = db.session.get(User, target_id)

            if user is None:
                return None, "المستخدم غير موجود"

            if target_id == self.user_id or self.user_id is None:
                self._user = user
                self.user_id = user.id

            return user, "تم العثور على المستخدم"

        except Exception:
            logger.exception("[USER] Failed to retrieve user")
            return None, "حدث خطأ أثناء استرجاع المستخدم"

    def get_user_by_id(self, user_id=None):
        return self.get_user(user_id=user_id)

    # ==================================================
    # UPDATE USER
    # ==================================================

    def update_user(self, name=None, password=None, user_id=None):

        try:
            user, message = self.get_user(user_id=user_id)

            if user is None:
                return None, message

            if name is not None:

                username = name.strip().lower()

                if not username or len(username) > 50:
                    return None, "اسم المستخدم غير صالح"

                if username != user.username:

                    existing_user = User.query.filter_by(
                        username=username
                    ).first()

                    if (
                        existing_user is not None
                        and existing_user.id != user.id
                    ):
                        return None, "اسم المستخدم موجود بالفعل"

            if password is not None:

                if not password or len(password) > 50:
                    return None, "كلمة المرور غير صالحة"

            if name is not None:
                user.username = username

            if password is not None:
                user.password = password

            db.session.commit()

            self._user = user
            self.user_id = user.id

            return user, "تم تحديث المستخدم بنجاح"

        except Exception:

            db.session.rollback()

            logger.exception("[USER] Failed to update user")

            return None, "حدث خطأ أثناء تحديث المستخدم"

    # ==================================================
    # CREATE USER
    # ==================================================

    def create_user(self, name, password):

        try:
            username = (name or "").strip().lower()

            if not username or len(username) > 50:
                return None, "اسم المستخدم غير صالح"

            if not password or len(password) > 50:
                return None, "كلمة المرور غير صالحة"

            existing_user = User.query.filter_by(
                username=username
            ).first()

            if existing_user is not None:
                return None, "اسم المستخدم موجود بالفعل"

            new_user = User(
                username=username,
                password=password,
            )

            db.session.add(new_user)
            db.session.commit()

            self._user = new_user
            self.user_id = new_user.id

            return new_user, "تم إنشاء المستخدم بنجاح"

        except Exception:

            db.session.rollback()

            logger.exception("[USER] Failed to create user")

            return None, "حدث خطأ أثناء إنشاء المستخدم"

    # ==================================================
    # AUTHENTICATION
    # ==================================================

    def authenticate(self, username, password):

        username = (username or "").strip().lower()

        self._user = None
        self.user_id = None

        if not username or not password:
            return None

        try:

            user = User.query.filter_by(
                username=username,
                password=password,
            ).first()

            if user is not None:
                self._user = user
                self.user_id = user.id

            return user

        except Exception:

            db.session.rollback()

            logger.exception("[USER] Authentication failed")

            return None

    # ==================================================
    # GET ALL USERS
    # ==================================================

    def get_all_users(self):
        return User.query.all()