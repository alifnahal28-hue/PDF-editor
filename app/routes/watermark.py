"""Watermark detection and removal API routes."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from app import watermark_engine
from app.request_helpers import apply_edit, get_session_manager

watermark_bp = Blueprint("watermark", __name__)


@watermark_bp.route("/api/sessions/<sid>/watermarks", methods=["GET"])
def scan_watermarks(sid: str):
    sess = get_session_manager().get_session(sid)
    with sess.lock:
        scan = watermark_engine.detect_watermarks(sess.current_pdf)
    return jsonify(scan)


@watermark_bp.route("/api/sessions/<sid>/watermarks/remove", methods=["POST"])
def remove_watermarks_route(sid: str):
    plan = request.get_json(force=True) or {}
    return apply_edit(
        sid,
        "Remove Watermarks",
        lambda src, dst: watermark_engine.remove_watermarks(src, dst, plan),
    )
