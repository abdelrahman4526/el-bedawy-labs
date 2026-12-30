import os
import logging

from logging.handlers import RotatingFileHandler

from flask import Flask
from flask_login import LoginManager
from flask_migrate import Migrate

from config import Config
from models.models import db, User

# ==================================================
# BLUEPRINTS
# ==================================================

from routes.login_routes import main_bp
from routes.user_routes import users_bp
from routes.platform_routes import platforms_bp
from routes.subscription_routes import subscription_bp
from routes.test_routes import test_bp
from routes.laboratory_routes import laboratory_bp
from routes.booking_routes import bookings_bp
from routes.complaint_routes import complaints_bp
from routes.feedback_routes import feedbacks_bp
from routes.inquiry_routes import inquiries_bp
from routes.page_routes import pages_bp
from routes.gmail_routes import gmail_auth_bp
from routes.webhook_routes import webhook_bp
from routes.health_routes import health_bp
from routes.public_routes import public_bp
from routes.omnichannel_routes import omnichannel_bp


# ==================================================
# LOGGING
# ==================================================

def setup_app_logging(app):

    log_level = getattr(
        logging,
        app.config.get("LOG_LEVEL", "INFO").upper(),
        logging.INFO,
    )

    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        force=True,
    )

    log_dir = os.path.join(
        os.getcwd(),
        "logs",
    )

    os.makedirs(log_dir, exist_ok=True)

    if not any(
        isinstance(handler, RotatingFileHandler)
        for handler in app.logger.handlers
    ):

        file_handler = RotatingFileHandler(
            os.path.join(log_dir, "badiwi.log"),
            maxBytes=10 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )

        file_handler.setLevel(log_level)

        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
            )
        )

        app.logger.addHandler(file_handler)


# ==================================================
# APPLICATION FACTORY
# ==================================================

def create_app(config_class=Config):

    app = Flask(__name__)

    app.config.from_object(config_class)

    setup_app_logging(app)

    # ==================================================
    # SECRET KEY
    # ==================================================

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY must be configured")

    # ==================================================
    # INITIALIZE EXTENSIONS
    # ==================================================

    db.init_app(app)
    from utils.timeutils import fmt_local
    app.add_template_filter(lambda dt, fmt="%Y-%m-%d %H:%M": fmt_local(dt, fmt, default="—"), "local_dt")
    Migrate(app, db)

    # ==================================================
    # LOGIN MANAGER
    # ==================================================

    login_manager = LoginManager()

    login_manager.login_view = "main.login"

    login_manager.login_message = (
        "يرجى تسجيل الدخول للوصول إلى هذه الصفحة"
    )

    login_manager.login_message_category = "warning"

    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):

        try:
            return db.session.get(User, int(user_id))

        except (ValueError, TypeError):
            return None

    # ==================================================
    # REGISTER BLUEPRINTS
    # ==================================================

    app.register_blueprint(main_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(platforms_bp)
    app.register_blueprint(subscription_bp)
    app.register_blueprint(test_bp)
    app.register_blueprint(laboratory_bp)
    app.register_blueprint(bookings_bp)
    app.register_blueprint(complaints_bp)
    app.register_blueprint(feedbacks_bp)
    app.register_blueprint(inquiries_bp)
    app.register_blueprint(pages_bp)
    app.register_blueprint(gmail_auth_bp)
    app.register_blueprint(webhook_bp)
    app.register_blueprint(health_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(omnichannel_bp)

    # ==================================================
    # GLOBAL TEMPLATE CONTEXT
    # ==================================================

    @app.context_processor
    def inject_global_counts():

        try:

            from services.domain.inquiry_service import InquiryService

            count = InquiryService.get_pending_inquiries_count()

        except Exception:

            db.session.rollback()

            app.logger.exception(
                "Failed to retrieve pending inquiries count"
            )

            count = 0

        return {
            "pending_inquiries_count": count,
        }

    # ==================================================
    # DATABASE INITIALIZATION
    # ==================================================

    auto_create_db = os.getenv(
        "DB_AUTO_CREATE", "true"
    ).lower() in ("true", "1", "yes")

    if auto_create_db:

        with app.app_context():

            try:

                db.create_all()

                app.logger.info(
                    "[DATABASE] All database tables initialized successfully"
                )

            except Exception:

                db.session.rollback()

                app.logger.exception(
                    "[DATABASE] Database initialization failed"
                )

                raise

    app.logger.info(
        "[APPLICATION] Badiwi application initialized successfully"
    )

    return app


# ==================================================
# APPLICATION INSTANCE
# ==================================================

app = create_app()


# ==================================================
# DEVELOPMENT SERVER
# ==================================================

if __name__ == "__main__":

    app.run(
        host="0.0.0.0",
        port=5000,
        debug=app.config.get("DEBUG", False),
    )