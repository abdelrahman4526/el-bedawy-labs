from flask import Blueprint, render_template, abort, current_app
from jinja2 import TemplateNotFound

public_bp = Blueprint("public", __name__)


@public_bp.route("/about")
def about():
    return _render_public("public/index.html")


@public_bp.route("/privacy")
def privacy():
    return _render_public("public/privacy.html")

def _render_public(template):
    try:
        return render_template(template)
    except TemplateNotFound:
        current_app.logger.error("Public template unavailable: %s", template)
        abort(503, description="Public page is not configured yet.")
