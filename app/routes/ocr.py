"""Offline OCR preview and page-application API route."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from app import ocr_engine
from app.request_helpers import apply_edit, get_session_manager

ocr_bp = Blueprint("ocr", __name__)


@ocr_bp.route("/api/sessions/<sid>/ocr", methods=["POST"])
def ocr_route(sid: str):
    sess = get_session_manager().get_session(sid)
    d = request.get_json(force=True)
    pidx = int(d["page_index"])
    mode = d.get("mode", "preview")
    dpi = int(d.get("dpi", 200))
    if mode == "preview":
        with sess.lock:
            items = ocr_engine.run_ocr_on_page(sess.current_pdf, pidx, dpi=dpi)
        return jsonify({"items": items})
    return apply_edit(
        sid,
        f"OCR Page {pidx + 1} ({mode})",
        lambda src, dst: ocr_engine.apply_ocr_to_page(src, dst, pidx, mode=mode, dpi=dpi),
    )
