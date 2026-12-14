"""Page rendering, inspection, raw stream, and page-manipulation API routes."""

from __future__ import annotations

import io
import os
import uuid

from flask import Blueprint, Response, jsonify, request, send_file

from app import pdf_editor_engine, pdf_inspector
from app.projects_store import ProjectStore
from app.request_helpers import apply_edit, get_session_manager, validate_pdf_upload

pages_bp = Blueprint("pages", __name__)


@pages_bp.route("/api/sessions/<sid>/pages/<int:pidx>/render", methods=["GET"])
def render_page(sid: str, pidx: int):
    sess = get_session_manager().get_session(sid)
    zoom = max(0.25, min(4.0, float(request.args.get("zoom", 1.5))))
    png = pdf_inspector.render_page_png(sess.current_pdf, pidx, zoom=zoom)
    resp = Response(png, mimetype="image/png")
    if request.args.get("rev"):
        resp.headers["Cache-Control"] = "public, max-age=3600, immutable"
    else:
        resp.headers["Cache-Control"] = "no-store"
    return resp


@pages_bp.route("/api/sessions/<sid>/pages/<int:pidx>/inspect", methods=["GET"])
def inspect_page_route(sid: str, pidx: int):
    sess = get_session_manager().get_session(sid)
    return jsonify(pdf_inspector.inspect_page(sess.current_pdf, pidx))


@pages_bp.route("/api/sessions/<sid>/pages/<int:pidx>/stream", methods=["GET"])
def get_stream(sid: str, pidx: int):
    sess = get_session_manager().get_session(sid)
    return jsonify({"stream": pdf_inspector.get_raw_content_stream(sess.current_pdf, pidx)})


@pages_bp.route("/api/sessions/<sid>/pages/<int:pidx>/stream", methods=["POST"])
def set_stream(sid: str, pidx: int):
    data = request.get_json(force=True)
    stream_text = data.get("stream", "")
    return apply_edit(
        sid,
        f"Edit Raw Stream p.{pidx + 1}",
        lambda src, dst: pdf_editor_engine.update_raw_stream(src, dst, pidx, stream_text),
    )


@pages_bp.route("/api/sessions/<sid>/pages/reorder", methods=["POST"])
def reorder_pages_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Reorder Pages",
        lambda src, dst: pdf_editor_engine.reorder_pages(src, dst, [int(i) for i in d["order"]]),
    )


@pages_bp.route("/api/sessions/<sid>/pages/rotate", methods=["POST"])
def rotate_page_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Rotate Page",
        lambda src, dst: pdf_editor_engine.rotate_page(
            src, dst, page_index=int(d["page_index"]), delta_deg=int(d.get("delta_deg", 90))
        ),
    )


@pages_bp.route("/api/sessions/<sid>/pages/crop", methods=["POST"])
def crop_page_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Crop Page",
        lambda src, dst: pdf_editor_engine.crop_page(
            src, dst, page_index=int(d["page_index"]), crop_bbox=[float(v) for v in d["bbox"]]
        ),
    )


@pages_bp.route("/api/sessions/<sid>/pages/duplicate", methods=["POST"])
def duplicate_page_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Duplicate Page",
        lambda src, dst: pdf_editor_engine.duplicate_page(src, dst, page_index=int(d["page_index"])),
    )


@pages_bp.route("/api/sessions/<sid>/pages/delete", methods=["POST"])
def delete_page_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Delete Page",
        lambda src, dst: pdf_editor_engine.delete_page(src, dst, page_index=int(d["page_index"])),
    )


@pages_bp.route("/api/sessions/<sid>/pages/insert_blank", methods=["POST"])
def insert_blank_route(sid: str):
    d = request.get_json(silent=True) or {}
    return apply_edit(
        sid,
        "Insert Blank Page",
        lambda src, dst: pdf_editor_engine.insert_blank_page(
            src,
            dst,
            insert_at=int(d.get("insert_at", -1)),
            width=float(d.get("width", 595.0)),
            height=float(d.get("height", 842.0)),
        ),
    )


@pages_bp.route("/api/sessions/<sid>/pages/merge", methods=["POST"])
def merge_pdf_route(sid: str):
    if "file" not in request.files:
        raise ValueError("Missing PDF file to merge")
    f = request.files["file"]
    validate_pdf_upload(f)
    safe_merge_name = ProjectStore.sanitize_filename(f.filename or "PDF")
    insert_at = int(request.form.get("insert_at", -1))
    tmp_extra = os.path.join(get_session_manager().get_session(sid).work_dir, f"merge_{uuid.uuid4().hex[:8]}.pdf")
    f.save(tmp_extra)
    try:
        return apply_edit(
            sid,
            f"Merge {safe_merge_name}",
            lambda src, dst: pdf_editor_engine.merge_pdf(src, tmp_extra, dst, insert_at=insert_at),
        )
    finally:
        if os.path.exists(tmp_extra):
            try:
                os.remove(tmp_extra)
            except OSError:
                pass


@pages_bp.route("/api/sessions/<sid>/pages/extract", methods=["POST"])
def extract_pages_route(sid: str):
    sess = get_session_manager().get_session(sid)
    d = request.get_json(force=True)
    indices = [int(i) for i in d["pages"]]
    out_tmp = os.path.join(sess.work_dir, f"extract_{uuid.uuid4().hex[:8]}.pdf")
    try:
        pdf_editor_engine.extract_pages(sess.current_pdf, out_tmp, indices)
        with open(out_tmp, "rb") as fh:
            payload = io.BytesIO(fh.read())
    finally:
        if os.path.exists(out_tmp):
            try:
                os.remove(out_tmp)
            except OSError:
                pass
    payload.seek(0)
    return send_file(payload, mimetype="application/pdf", as_attachment=True, download_name="extracted_pages.pdf")
