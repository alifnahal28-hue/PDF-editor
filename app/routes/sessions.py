"""Session creation, info, Undo/Redo, and PDF export routes."""

from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request, send_file

from app import pdf_editor_engine, sample_generator
from app.projects_store import ProjectStore
from app.request_helpers import get_session_manager, validate_pdf_upload

logger = logging.getLogger(__name__)
sessions_bp = Blueprint("sessions", __name__)


def _with_sync_warning(doc_state: dict, sess) -> dict:
    warning = getattr(sess, "last_sync_warning", None)
    if warning:
        doc_state["sync_warning"] = warning
    return doc_state


@sessions_bp.route("/api/sessions/upload", methods=["POST"])
def upload_pdf():
    if "file" not in request.files:
        raise ValueError("No PDF file uploaded")
    f = request.files["file"]
    validate_pdf_upload(f)
    fname = ProjectStore.sanitize_filename(f.filename or "document.pdf")

    def save_uploaded(dst: str) -> None:
        f.save(dst)

    mgr = get_session_manager()
    try:
        sess = mgr.new_session(fname, save_uploaded, label="Uploaded PDF")
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("Failed to open uploaded PDF %r: %s", fname, exc, exc_info=True)
        raise ValueError("Could not open PDF file. Please verify it is a valid, unencrypted PDF.") from exc
    with sess.lock:
        doc_state = _with_sync_warning(sess.state_dict(), sess)
        doc_state["page_data"] = mgr.active_page_data(sess, 0)
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/blank", methods=["POST"])
def blank_pdf():
    data = request.get_json(silent=True) or {}
    w = float(data.get("width", 595.0))
    h = float(data.get("height", 842.0))
    if not (10.0 <= w <= 14400.0 and 10.0 <= h <= 14400.0):
        raise ValueError("Page dimensions must be between 10 and 14400 points.")
    mgr = get_session_manager()
    sess = mgr.new_session(
        "untitled.pdf",
        lambda dst: pdf_editor_engine.create_blank_pdf(dst, width=w, height=h),
        label="New Blank PDF",
    )
    with sess.lock:
        doc_state = _with_sync_warning(sess.state_dict(), sess)
        doc_state["page_data"] = mgr.active_page_data(sess, 0)
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/demo", methods=["POST"])
def demo_pdf():
    data = request.get_json(silent=True) or {}
    kind = data.get("kind", "vector")
    mgr = get_session_manager()
    if kind == "scanned":
        sess = mgr.new_session(
            "demo_scanned_watermarked.pdf",
            lambda dst: sample_generator.generate_scanned_demo_pdf(dst),
            label="Demo Scanned PDF",
        )
    else:
        sess = mgr.new_session(
            "demo_watermarked_report.pdf",
            lambda dst: sample_generator.generate_demo_pdf(dst),
            label="Demo Watermarked PDF",
        )
    with sess.lock:
        doc_state = _with_sync_warning(sess.state_dict(), sess)
        doc_state["page_data"] = mgr.active_page_data(sess, 0)
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/<sid>/info", methods=["GET"])
def session_info(sid: str):
    mgr = get_session_manager()
    sess = mgr.get_session(sid)
    with sess.lock:
        doc_state = sess.state_dict()
        if request.args.get("include_page") == "1":
            pidx = int(request.args.get("page_index", 0))
            doc_state["page_data"] = mgr.active_page_data(sess, pidx)
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/<sid>/undo", methods=["POST"])
def undo(sid: str):
    mgr = get_session_manager()
    sess = mgr.get_session(sid)
    data = request.get_json(silent=True) or {}
    pidx = int(data.get("page_index", 0))
    with sess.lock:
        if not sess.undo():
            return jsonify({"error": "Nothing to undo"}), 400
        sync_warning = mgr.sync_store(sess, f"Undo: {sess.labels[sess.cursor]}")
        doc_state = sess.state_dict()
        doc_state["page_data"] = mgr.active_page_data(sess, pidx)
        if sync_warning:
            doc_state["sync_warning"] = sync_warning
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/<sid>/redo", methods=["POST"])
def redo(sid: str):
    mgr = get_session_manager()
    sess = mgr.get_session(sid)
    data = request.get_json(silent=True) or {}
    pidx = int(data.get("page_index", 0))
    with sess.lock:
        if not sess.redo():
            return jsonify({"error": "Nothing to redo"}), 400
        sync_warning = mgr.sync_store(sess, f"Redo: {sess.labels[sess.cursor]}")
        doc_state = sess.state_dict()
        doc_state["page_data"] = mgr.active_page_data(sess, pidx)
        if sync_warning:
            doc_state["sync_warning"] = sync_warning
    return jsonify(doc_state)


@sessions_bp.route("/api/sessions/<sid>/download", methods=["GET"])
def download_pdf(sid: str):
    sess = get_session_manager().get_session(sid)
    with sess.lock:
        out_name = sess.filename
        if not out_name.lower().endswith(".pdf"):
            out_name += ".pdf"
        return send_file(sess.current_pdf, mimetype="application/pdf", as_attachment=True, download_name=out_name)
