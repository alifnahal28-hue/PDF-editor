"""Home, healthcheck, and persistent Recent Projects API routes."""

from __future__ import annotations

import os

from flask import Blueprint, current_app, jsonify, render_template, request, send_file

from app import __version__
from app.projects_store import ProjectNotFoundError
from app.request_helpers import get_project_store, get_session_manager

projects_bp = Blueprint("projects", __name__)


@projects_bp.route("/healthz", methods=["GET"])
def healthz():
    return jsonify({"ok": True, "version": __version__})


@projects_bp.route("/")
def index():
    initial_sid = current_app.config.get("INITIAL_SESSION_ID", "")
    return render_template("index.html", initial_session_id=initial_sid, app_version=__version__)


@projects_bp.route("/api/projects", methods=["GET"])
def list_projects():
    projects = get_project_store().list_projects()
    for p in projects:
        p["thumb_url"] = f"/api/projects/{p['project_id']}/thumb?v={int(float(p.get('updated_ts', 0)) * 1000)}"
    return jsonify({"projects": projects})


@projects_bp.route("/api/projects/<pid>/thumb", methods=["GET"])
def project_thumb(pid: str):
    _, thumb_path, _ = get_project_store().get_project_paths(pid)
    if not os.path.isfile(thumb_path):
        raise ProjectNotFoundError(f"Thumbnail not found for {pid}")
    resp = send_file(thumb_path, mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@projects_bp.route("/api/projects/<pid>/open", methods=["POST"])
def open_project(pid: str):
    mgr = get_session_manager()
    sess = mgr.get_session(pid)
    data = request.get_json(silent=True) or {}
    pidx = int(data.get("page_index", 0))
    with sess.lock:
        doc_state = sess.state_dict()
        doc_state["page_data"] = mgr.active_page_data(sess, pidx)
    return jsonify(doc_state)


@projects_bp.route("/api/projects/<pid>/rename", methods=["POST"])
def rename_project(pid: str):
    data = request.get_json(force=True)
    new_name = str(data.get("filename", "")).strip()
    if not new_name:
        raise ValueError("Filename cannot be empty")
    entry = get_project_store().rename_project(pid, new_name)
    get_session_manager().rename_session(pid, entry["filename"])
    return jsonify({"project": entry})


@projects_bp.route("/api/projects/<pid>", methods=["DELETE"])
def delete_project(pid: str):
    get_session_manager().remove_session(pid)
    get_project_store().delete_project(pid)
    return jsonify({"ok": True})
