"""Blueprint registration for OmniPDF Studio API routes."""

from __future__ import annotations

from flask import Flask

from app.routes.editing import editing_bp
from app.routes.ocr import ocr_bp
from app.routes.pages import pages_bp
from app.routes.projects import projects_bp
from app.routes.sessions import sessions_bp
from app.routes.watermark import watermark_bp


def register_blueprints(app: Flask) -> None:
    """Register all modular API blueprints on the Flask application."""
    for bp in (projects_bp, sessions_bp, pages_bp, editing_bp, watermark_bp, ocr_bp):
        app.register_blueprint(bp)
