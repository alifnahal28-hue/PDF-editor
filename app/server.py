"""Flask application factory for OmniPDF Studio.

Note: Sessions and Undo/Redo history are process-local (`SessionManager`) and must run under
a single worker process (`--workers 1 --threads N`). See `README.md` for multi-worker scaling.
"""

from __future__ import annotations

import os
import shutil

from flask import Flask

from app.projects_store import ProjectStore
from app.request_helpers import register_error_handlers
from app.routes import register_blueprints
from app.session_manager import PdfSession, SessionManager

__all__ = ["PdfSession", "SessionManager", "create_app"]


DEFAULT_MAX_UPLOAD_BYTES = 200 * 1024 * 1024  # 200 MB


def create_app(
    sessions_root: str | None = None,
    initial_pdf_path: str | None = None,
    session_ttl_seconds: float | None = None,
    max_content_length: int | None = None,
) -> Flask:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    app = Flask(
        __name__,
        template_folder=os.path.join(base_dir, "templates"),
        static_folder=os.path.join(base_dir, "static"),
    )
    if max_content_length is not None:
        app.config["MAX_CONTENT_LENGTH"] = int(max_content_length)
    elif os.environ.get("OMNIPDF_MAX_UPLOAD_MB"):
        app.config["MAX_CONTENT_LENGTH"] = int(float(os.environ["OMNIPDF_MAX_UPLOAD_MB"]) * 1024 * 1024)
    else:
        app.config["MAX_CONTENT_LENGTH"] = DEFAULT_MAX_UPLOAD_BYTES

    root_dir = (
        sessions_root
        or os.environ.get("OMNIPDF_DATA_DIR")
        or os.path.join(os.path.expanduser("~"), ".omnipdf_studio", "projects")
    )
    os.makedirs(root_dir, exist_ok=True)

    store = ProjectStore(root_dir)
    manager = SessionManager(root_dir, store, idle_ttl_seconds=session_ttl_seconds)

    app.extensions["project_store"] = store
    app.extensions["session_manager"] = manager

    initial_session_id = ""
    if initial_pdf_path and os.path.isfile(initial_pdf_path):
        sess = manager.new_session(
            os.path.basename(initial_pdf_path),
            lambda dst: shutil.copyfile(initial_pdf_path, dst),
            label="Opened CLI PDF",
        )
        initial_session_id = sess.session_id
    app.config["INITIAL_SESSION_ID"] = initial_session_id

    register_error_handlers(app)
    register_blueprints(app)
    return app
