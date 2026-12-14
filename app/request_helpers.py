"""Shared Flask request-parsing, edit execution, and error-handling helpers."""

from __future__ import annotations

import base64
import binascii
import io
import logging
import os
from typing import Any, Callable

from flask import Flask, current_app, jsonify, request
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import HTTPException

from app.projects_store import ProjectStore
from app.session_manager import SessionManager

logger = logging.getLogger(__name__)


def validate_pdf_upload(file_storage: FileStorage) -> None:
    """Verify the uploaded stream begins with a valid `%PDF-` header within the first 1024 bytes."""
    stream = file_storage.stream
    pos = stream.tell()
    try:
        header = stream.read(1024)
    finally:
        stream.seek(pos)
    if b"%PDF-" not in header:
        raise ValueError("Uploaded file is not a valid PDF (missing %PDF- header)")


def get_session_manager() -> SessionManager:
    """Return the active SessionManager bound to the Flask app."""
    return current_app.extensions["session_manager"]


def get_project_store() -> ProjectStore:
    """Return the active ProjectStore bound to the Flask app."""
    return current_app.extensions["project_store"]


def decode_image_payload() -> bytes:
    """Read and verify image bytes from multipart file field `file` or JSON base64 `image_b64`."""
    if "file" in request.files:
        raw = request.files["file"].read()
    else:
        data = request.get_json(silent=True) or {}
        b64 = data.get("image_b64", "")
        if "," in b64:
            b64 = b64.split(",", 1)[1]
        if not b64:
            raise ValueError("Missing image file or image_b64 payload")
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("Invalid base64 image payload") from exc
    if not raw:
        raise ValueError("Empty image payload")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.verify()
    except Exception as exc:
        raise ValueError("Uploaded data is not a valid image") from exc
    return raw


def extract_active_page_index(active_page: int | None = None) -> int:
    """Determine the active page index from explicit argument, JSON body, form, or query params."""
    if active_page is not None:
        return int(active_page)
    data = request.get_json(silent=True) or {}
    if "active_page" in data:
        return int(data["active_page"])
    if "page_index" in data:
        return int(data["page_index"])
    if request.form.get("active_page"):
        return int(request.form["active_page"])
    if request.form.get("page_index"):
        return int(request.form["page_index"])
    if request.args.get("page_index"):
        return int(request.args["page_index"])
    return 0


def apply_edit(
    sid: str,
    label: str,
    fn: Callable[[str, str], dict[str, Any]],
    active_page: int | None = None,
) -> Any:
    """Execute a PDF edit callback under the session lock and return updated doc + page_data JSON."""
    mgr = get_session_manager()
    sess = mgr.get_session(sid)
    with sess.lock:
        out_path = sess.next_snapshot_path()
        result = fn(sess.current_pdf, out_path)
        if not os.path.exists(out_path):
            raise RuntimeError("Edit operation did not produce an output PDF")
        sess.push_snapshot(out_path, label=label)
        doc_state = sess.state_dict()
        mgr.sync_store(sess, label, page_count=doc_state.get("page_count"))
        pidx = extract_active_page_index(active_page)
        page_data = mgr.active_page_data(sess, pidx)
    return jsonify({"result": result, "doc": doc_state, "page_data": page_data})


def register_error_handlers(app: Flask) -> None:
    """Register uniform JSON exception handlers on the Flask application."""

    @app.errorhandler(Exception)
    def handle_error(err: Exception):
        if isinstance(err, HTTPException):
            return jsonify({"error": err.description}), int(err.code or 500)
        if isinstance(err, KeyError):
            return jsonify({"error": str(err)}), 404
        if isinstance(err, (ValueError, IndexError)):
            return jsonify({"error": str(err)}), 400
        logger.exception("Unhandled server error on %s %s", request.method, request.path)
        return jsonify({"error": "An internal server error occurred."}), 500
