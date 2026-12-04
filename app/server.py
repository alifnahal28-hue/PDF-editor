"""Flask local server and session-based Undo/Redo API for OmniPDF Studio."""

from __future__ import annotations

import base64
import io
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from flask import Flask, Response, jsonify, render_template, request, send_file
import pymupdf
from werkzeug.exceptions import HTTPException

from app import __version__, ocr_engine, pdf_editor_engine, pdf_inspector, sample_generator, watermark_engine
from app.projects_store import ProjectStore


@dataclass
class PdfSession:
    session_id: str
    filename: str
    work_dir: str
    snapshots: list[str] = field(default_factory=list)
    cursor: int = -1
    labels: list[str] = field(default_factory=list)

    @property
    def current_pdf(self) -> str:
        return self.snapshots[self.cursor]

    def push_snapshot(self, path: str, label: str = "Edit") -> None:
        # Discard redo branch
        for old in self.snapshots[self.cursor + 1 :]:
            if os.path.exists(old):
                try:
                    os.remove(old)
                except OSError:
                    pass
        self.snapshots = self.snapshots[: self.cursor + 1]
        self.labels = self.labels[: self.cursor + 1]

        # Keep up to 40 history states per session to bound disk usage
        if len(self.snapshots) >= 40:
            dropped = self.snapshots.pop(0)
            self.labels.pop(0)
            if os.path.exists(dropped):
                try:
                    os.remove(dropped)
                except OSError:
                    pass
            self.cursor -= 1

        self.snapshots.append(path)
        self.labels.append(label)
        self.cursor = len(self.snapshots) - 1

    def next_snapshot_path(self) -> str:
        return os.path.join(self.work_dir, f"rev_{uuid.uuid4().hex[:10]}.pdf")

    def can_undo(self) -> bool:
        return self.cursor > 0

    def can_redo(self) -> bool:
        return 0 <= self.cursor < len(self.snapshots) - 1

    def undo(self) -> bool:
        if not self.can_undo():
            return False
        self.cursor -= 1
        return True

    def redo(self) -> bool:
        if not self.can_redo():
            return False
        self.cursor += 1
        return True

    @property
    def revision(self) -> str:
        return f"{self.cursor}_{os.path.splitext(os.path.basename(self.current_pdf))[0]}"

    def state_dict(self) -> dict[str, Any]:
        info = dict(pdf_inspector.inspect_document(self.current_pdf, include_xobjects=False))
        info["session_id"] = self.session_id
        info["filename"] = self.filename
        info["revision"] = self.revision
        info["can_undo"] = self.can_undo()
        info["can_redo"] = self.can_redo()
        info["history_index"] = self.cursor
        info["history_count"] = len(self.snapshots)
        info["last_action"] = self.labels[self.cursor] if self.cursor >= 0 else ""
        return info


def _decode_image_payload() -> bytes:
    """Read image bytes either from multipart file field `file` or JSON base64 `image_b64`."""
    if "file" in request.files:
        return request.files["file"].read()
    data = request.get_json(silent=True) or {}
    b64 = data.get("image_b64", "")
    if "," in b64:
        b64 = b64.split(",", 1)[1]
    if not b64:
        raise ValueError("Missing image file or image_b64 payload")
    return base64.b64decode(b64)


def create_app(sessions_root: str | None = None, initial_pdf_path: str | None = None) -> Flask:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    app = Flask(
        __name__,
        template_folder=os.path.join(base_dir, "templates"),
        static_folder=os.path.join(base_dir, "static"),
    )
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200 MB PDFs supported
    root_dir = (
        sessions_root
        or os.environ.get("OMNIPDF_DATA_DIR")
        or os.path.join(os.path.expanduser("~"), ".omnipdf_studio", "projects")
    )
    os.makedirs(root_dir, exist_ok=True)
    store = ProjectStore(root_dir)
    sessions: dict[str, PdfSession] = {}

    def _sync_store(sess: PdfSession, label: str, page_count: int | None = None) -> None:
        try:
            store.upsert_project(
                project_id=sess.session_id,
                filename=sess.filename,
                pdf_path=sess.current_pdf,
                last_action=label,
                page_count=page_count,
            )
        except Exception:
            pass

    def _new_session(
        filename: str,
        builder: Callable[[str], None],
        label: str = "Open",
        sid: str | None = None,
    ) -> PdfSession:
        sid = ProjectStore.validate_id(sid) if sid else uuid.uuid4().hex[:12]
        sdir = os.path.join(root_dir, sid)
        existed = os.path.isdir(sdir)
        os.makedirs(sdir, exist_ok=True)
        sess = PdfSession(session_id=sid, filename=filename, work_dir=sdir)
        first_path = sess.next_snapshot_path()
        try:
            builder(first_path)
            with pymupdf.open(first_path) as doc:
                if doc.needs_pass:
                    raise ValueError("Password-protected PDFs are not supported")
                if len(doc) < 1:
                    raise ValueError("PDF has no pages")
            sess.push_snapshot(first_path, label=label)
            sessions[sid] = sess
            _sync_store(sess, label)
            return sess
        except Exception:
            if not existed:
                shutil.rmtree(sdir, ignore_errors=True)
            raise

    def _get_session(sid: str) -> PdfSession:
        ProjectStore.validate_id(sid)
        sess = sessions.get(sid)
        if not sess:
            # Lazily reopen persisted project if server restarted
            latest_pdf, _, fname = store.get_project_paths(sid)
            sess = _new_session(
                fname,
                lambda dst: shutil.copyfile(latest_pdf, dst),
                label="Reopened",
                sid=sid,
            )
        return sess

    def _active_page_data(sess: PdfSession, pidx_hint: int | None = None) -> dict[str, Any]:
        doc_state = sess.state_dict()
        pcount = max(1, int(doc_state.get("page_count", 1)))
        idx = max(0, min(pcount - 1, int(pidx_hint if pidx_hint is not None else 0)))
        return pdf_inspector.inspect_page(sess.current_pdf, idx)

    def _apply_edit(sid: str, label: str, fn: Callable[[str, str], dict[str, Any]], active_page: int | None = None) -> Any:
        sess = _get_session(sid)
        out_path = sess.next_snapshot_path()
        result = fn(sess.current_pdf, out_path)
        if not os.path.exists(out_path):
            raise RuntimeError("Edit operation did not produce an output PDF")
        sess.push_snapshot(out_path, label=label)
        doc_state = sess.state_dict()
        _sync_store(sess, label, page_count=doc_state.get("page_count"))

        pidx = active_page
        if pidx is None:
            data = request.get_json(silent=True) or {}
            if "active_page" in data:
                pidx = int(data["active_page"])
            elif "page_index" in data:
                pidx = int(data["page_index"])
            elif request.form.get("active_page"):
                pidx = int(request.form["active_page"])
            elif request.form.get("page_index"):
                pidx = int(request.form["page_index"])
            elif request.args.get("page_index"):
                pidx = int(request.args["page_index"])
            else:
                pidx = 0
        page_data = _active_page_data(sess, pidx)
        return jsonify({"result": result, "doc": doc_state, "page_data": page_data})

    # Pre-seed an initial session if launched with a CLI file path
    initial_session_id: str | None = None
    if initial_pdf_path and os.path.isfile(initial_pdf_path):
        s = _new_session(
            os.path.basename(initial_pdf_path),
            lambda dst: shutil.copyfile(initial_pdf_path, dst),
            label="Opened CLI PDF",
        )
        initial_session_id = s.session_id

    @app.errorhandler(Exception)
    def handle_error(err: Exception):
        if isinstance(err, HTTPException):
            return jsonify({"error": err.description}), int(err.code or 500)
        code = 404 if isinstance(err, KeyError) else 400 if isinstance(err, (ValueError, IndexError)) else 500
        return jsonify({"error": str(err)}), code

    @app.route("/healthz", methods=["GET"])
    def healthz():
        return jsonify({"ok": True, "version": __version__})

    @app.route("/")
    def index():
        return render_template("index.html", initial_session_id=initial_session_id or "", app_version=__version__)

    # --- Persistent Start Menu / Recent Projects API ---
    @app.route("/api/projects", methods=["GET"])
    def list_projects():
        projects = store.list_projects()
        for p in projects:
            p["thumb_url"] = f"/api/projects/{p['project_id']}/thumb?v={int(float(p.get('updated_ts', 0)) * 1000)}"
        return jsonify({"projects": projects})

    @app.route("/api/projects/<pid>/thumb", methods=["GET"])
    def project_thumb(pid: str):
        _, thumb_path, _ = store.get_project_paths(pid)
        if not os.path.isfile(thumb_path):
            raise KeyError(f"Thumbnail not found for {pid}")
        resp = send_file(thumb_path, mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    @app.route("/api/projects/<pid>/open", methods=["POST"])
    def open_project(pid: str):
        sess = _get_session(pid)
        data = request.get_json(silent=True) or {}
        pidx = int(data.get("page_index", 0))
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, pidx)
        return jsonify(doc_state)

    @app.route("/api/projects/<pid>/rename", methods=["POST"])
    def rename_project(pid: str):
        data = request.get_json(force=True)
        new_name = str(data.get("filename", "")).strip()
        if not new_name:
            raise ValueError("Filename cannot be empty")
        entry = store.rename_project(pid, new_name)
        if pid in sessions:
            sessions[pid].filename = entry["filename"]
        return jsonify({"project": entry})

    @app.route("/api/projects/<pid>", methods=["DELETE"])
    def delete_project(pid: str):
        sessions.pop(pid, None)
        store.delete_project(pid)
        return jsonify({"ok": True})

    @app.route("/api/sessions/upload", methods=["POST"])
    def upload_pdf():
        if "file" not in request.files:
            raise ValueError("No PDF file uploaded")
        f = request.files["file"]
        fname = os.path.basename(f.filename or "document.pdf")
        if not fname.lower().endswith(".pdf"):
            fname += ".pdf"

        def save_uploaded(dst: str) -> None:
            f.save(dst)

        try:
            sess = _new_session(fname, save_uploaded, label="Uploaded PDF")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"Could not open PDF file: {exc}") from exc
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, 0)
        return jsonify(doc_state)

    @app.route("/api/sessions/blank", methods=["POST"])
    def blank_pdf():
        data = request.get_json(silent=True) or {}
        w = float(data.get("width", 595.0))
        h = float(data.get("height", 842.0))
        sess = _new_session(
            "untitled.pdf",
            lambda dst: pdf_editor_engine.create_blank_pdf(dst, width=w, height=h),
            label="New Blank PDF",
        )
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, 0)
        return jsonify(doc_state)

    @app.route("/api/sessions/demo", methods=["POST"])
    def demo_pdf():
        data = request.get_json(silent=True) or {}
        kind = data.get("kind", "vector")
        if kind == "scanned":
            sess = _new_session(
                "demo_scanned_watermarked.pdf",
                lambda dst: sample_generator.generate_scanned_demo_pdf(dst),
                label="Demo Scanned PDF",
            )
        else:
            sess = _new_session(
                "demo_watermarked_report.pdf",
                lambda dst: sample_generator.generate_demo_pdf(dst),
                label="Demo Watermarked PDF",
            )
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, 0)
        return jsonify(doc_state)

    @app.route("/api/sessions/<sid>/info", methods=["GET"])
    def session_info(sid: str):
        sess = _get_session(sid)
        doc_state = sess.state_dict()
        if request.args.get("include_page") == "1":
            pidx = int(request.args.get("page_index", 0))
            doc_state["page_data"] = _active_page_data(sess, pidx)
        return jsonify(doc_state)

    @app.route("/api/sessions/<sid>/undo", methods=["POST"])
    def undo(sid: str):
        sess = _get_session(sid)
        if not sess.undo():
            return jsonify({"error": "Nothing to undo"}), 400
        _sync_store(sess, f"Undo: {sess.labels[sess.cursor]}")
        data = request.get_json(silent=True) or {}
        pidx = int(data.get("page_index", 0))
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, pidx)
        return jsonify(doc_state)

    @app.route("/api/sessions/<sid>/redo", methods=["POST"])
    def redo(sid: str):
        sess = _get_session(sid)
        if not sess.redo():
            return jsonify({"error": "Nothing to redo"}), 400
        _sync_store(sess, f"Redo: {sess.labels[sess.cursor]}")
        data = request.get_json(silent=True) or {}
        pidx = int(data.get("page_index", 0))
        doc_state = sess.state_dict()
        doc_state["page_data"] = _active_page_data(sess, pidx)
        return jsonify(doc_state)

    @app.route("/api/sessions/<sid>/download", methods=["GET"])
    def download_pdf(sid: str):
        sess = _get_session(sid)
        out_name = sess.filename
        if not out_name.lower().endswith(".pdf"):
            out_name += ".pdf"
        return send_file(sess.current_pdf, mimetype="application/pdf", as_attachment=True, download_name=out_name)

    @app.route("/api/sessions/<sid>/pages/<int:pidx>/render", methods=["GET"])
    def render_page(sid: str, pidx: int):
        sess = _get_session(sid)
        zoom = max(0.25, min(4.0, float(request.args.get("zoom", 1.5))))
        png = pdf_inspector.render_page_png(sess.current_pdf, pidx, zoom=zoom)
        resp = Response(png, mimetype="image/png")
        if request.args.get("rev"):
            resp.headers["Cache-Control"] = "public, max-age=3600, immutable"
        else:
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/api/sessions/<sid>/pages/<int:pidx>/inspect", methods=["GET"])
    def inspect_page_route(sid: str, pidx: int):
        sess = _get_session(sid)
        return jsonify(pdf_inspector.inspect_page(sess.current_pdf, pidx))

    @app.route("/api/sessions/<sid>/pages/<int:pidx>/stream", methods=["GET"])
    def get_stream(sid: str, pidx: int):
        sess = _get_session(sid)
        return jsonify({"stream": pdf_inspector.get_raw_content_stream(sess.current_pdf, pidx)})

    @app.route("/api/sessions/<sid>/pages/<int:pidx>/stream", methods=["POST"])
    def set_stream(sid: str, pidx: int):
        data = request.get_json(force=True)
        stream_text = data.get("stream", "")
        return _apply_edit(
            sid,
            f"Edit Raw Stream p.{pidx + 1}",
            lambda src, dst: pdf_editor_engine.update_raw_stream(src, dst, pidx, stream_text),
        )

    @app.route("/api/sessions/<sid>/images/<int:xref>", methods=["GET"])
    def get_image(sid: str, xref: int):
        sess = _get_session(sid)
        raw, mime = pdf_inspector.extract_image_data_uri(sess.current_pdf, xref)
        dl = request.args.get("download") == "1"
        ext = "jpg" if mime == "image/jpeg" else mime.split("/")[-1]
        return send_file(
            io.BytesIO(raw),
            mimetype=mime,
            as_attachment=dl,
            download_name=f"image_{xref}.{ext}",
        )

    @app.route("/api/sessions/<sid>/watermarks", methods=["GET"])
    def scan_watermarks(sid: str):
        sess = _get_session(sid)
        return jsonify(watermark_engine.detect_watermarks(sess.current_pdf))

    @app.route("/api/sessions/<sid>/watermarks/remove", methods=["POST"])
    def remove_watermarks_route(sid: str):
        plan = request.get_json(force=True) or {}
        return _apply_edit(
            sid,
            "Remove Watermarks",
            lambda src, dst: watermark_engine.remove_watermarks(src, dst, plan),
        )

    @app.route("/api/sessions/<sid>/text/edit", methods=["POST"])
    def edit_text_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Edit Text",
            lambda src, dst: pdf_editor_engine.edit_text_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                old_bbox=d["old_bbox"],
                new_text=d["new_text"],
                new_bbox=d.get("new_bbox"),
                font=d.get("font", "helv"),
                fontsize=float(d.get("fontsize", 12.0)),
                color=d.get("color", "#000000"),
                bold=bool(d.get("bold", False)),
                italic=bool(d.get("italic", False)),
                angle=float(d.get("angle", 0.0)),
                align=d.get("align", "left"),
                old_text=d.get("old_text"),
                old_angle=float(d.get("old_angle", 0.0)),
                cover_bg=d.get("cover_bg"),
            ),
        )

    @app.route("/api/sessions/<sid>/text/add", methods=["POST"])
    def add_text_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Add Text",
            lambda src, dst: pdf_editor_engine.add_text_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                x=float(d["x"]),
                y=float(d["y"]),
                text=d["text"],
                font=d.get("font", "helv"),
                fontsize=float(d.get("fontsize", 14.0)),
                color=d.get("color", "#000000"),
                bold=bool(d.get("bold", False)),
                italic=bool(d.get("italic", False)),
                angle=float(d.get("angle", 0.0)),
                width=d.get("width"),
                align=d.get("align", "left"),
                opacity=float(d.get("opacity", 1.0)),
            ),
        )

    @app.route("/api/sessions/<sid>/text/delete", methods=["POST"])
    def delete_text_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Delete Text",
            lambda src, dst: pdf_editor_engine.delete_text_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                bbox=d["bbox"],
                exact_text=d.get("exact_text"),
                angle=float(d.get("angle", 0.0)),
            ),
        )

    @app.route("/api/sessions/<sid>/images/add", methods=["POST"])
    def add_image_route(sid: str):
        if request.content_type and "multipart/form-data" in request.content_type:
            img_bytes = _decode_image_payload()
            pidx = int(request.form["page_index"])
            bbox = [float(request.form[k]) for k in ("x0", "y0", "x1", "y1")]
            angle = float(request.form.get("angle", 0.0))
            opacity = float(request.form.get("opacity", 1.0))
        else:
            d = request.get_json(force=True)
            img_bytes = _decode_image_payload()
            pidx = int(d["page_index"])
            bbox = [float(v) for v in d["bbox"]]
            angle = float(d.get("angle", 0.0))
            opacity = float(d.get("opacity", 1.0))
        return _apply_edit(
            sid,
            "Add Image",
            lambda src, dst: pdf_editor_engine.add_image_element(src, dst, pidx, img_bytes, bbox, angle, opacity),
        )

    @app.route("/api/sessions/<sid>/images/transform", methods=["POST"])
    def transform_image_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Edit Image",
            lambda src, dst: pdf_editor_engine.transform_image_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                xref=int(d["xref"]),
                old_bbox=d["old_bbox"],
                new_bbox=d.get("new_bbox", d["old_bbox"]),
                angle=float(d.get("angle", 0.0)),
                opacity=float(d.get("opacity", 1.0)),
                flip_h=bool(d.get("flip_h", False)),
                flip_v=bool(d.get("flip_v", False)),
                brightness=float(d.get("brightness", 1.0)),
                contrast=float(d.get("contrast", 1.0)),
                grayscale=bool(d.get("grayscale", False)),
            ),
        )

    @app.route("/api/sessions/<sid>/images/replace", methods=["POST"])
    def replace_image_route(sid: str):
        if request.content_type and "multipart/form-data" in request.content_type:
            img_bytes = _decode_image_payload()
            pidx = int(request.form["page_index"])
            old_bbox = [float(request.form[k]) for k in ("x0", "y0", "x1", "y1")]
            old_xref = int(request.form["xref"]) if request.form.get("xref") else None
        else:
            d = request.get_json(force=True)
            img_bytes = _decode_image_payload()
            pidx = int(d["page_index"])
            old_bbox = [float(v) for v in d["old_bbox"]]
            old_xref = int(d["xref"]) if d.get("xref") is not None else None
        return _apply_edit(
            sid,
            "Replace Image",
            lambda src, dst: pdf_editor_engine.replace_image_element(src, dst, pidx, old_bbox, img_bytes, old_xref),
        )

    @app.route("/api/sessions/<sid>/images/delete", methods=["POST"])
    def delete_image_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Delete Image",
            lambda src, dst: pdf_editor_engine.delete_image_element(
                src, dst, page_index=int(d["page_index"]), bbox=d["bbox"], xref=d.get("xref")
            ),
        )

    @app.route("/api/sessions/<sid>/vectors/add", methods=["POST"])
    def add_vector_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            f"Add {d.get('shape_type', 'Shape').title()}",
            lambda src, dst: pdf_editor_engine.add_shape_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                shape_type=d.get("shape_type", "rect"),
                bbox=d.get("bbox"),
                stroke_color=d.get("stroke_color", "#2563eb"),
                fill_color=d.get("fill_color"),
                stroke_width=float(d.get("stroke_width", 2.0)),
                opacity=float(d.get("opacity", 1.0)),
                points=d.get("points"),
            ),
        )

    @app.route("/api/sessions/<sid>/vectors/edit", methods=["POST"])
    def edit_vector_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Edit Vector Graphic",
            lambda src, dst: pdf_editor_engine.edit_vector_element(
                src,
                dst,
                page_index=int(d["page_index"]),
                drawing_index=int(d["drawing_index"]),
                old_bbox=d["old_bbox"],
                new_bbox=d.get("new_bbox"),
                stroke_color=d.get("stroke_color"),
                fill_color=d.get("fill_color"),
                stroke_width=float(d["stroke_width"]) if d.get("stroke_width") is not None else None,
                opacity=float(d["opacity"]) if d.get("opacity") is not None else None,
            ),
        )

    @app.route("/api/sessions/<sid>/vectors/delete", methods=["POST"])
    def delete_vector_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Delete Vector Graphic",
            lambda src, dst: pdf_editor_engine.delete_vector_element(
                src, dst, page_index=int(d["page_index"]), bbox=d["bbox"]
            ),
        )

    @app.route("/api/sessions/<sid>/redact", methods=["POST"])
    def redact_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Permanent Redaction",
            lambda src, dst: pdf_editor_engine.apply_redact_box(
                src,
                dst,
                page_index=int(d["page_index"]),
                bbox=d["bbox"],
                fill_color=d.get("fill_color", "#000000"),
            ),
        )

    @app.route("/api/sessions/<sid>/annotations/add", methods=["POST"])
    def add_annot_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Add Annotation",
            lambda src, dst: pdf_editor_engine.add_annotation(
                src,
                dst,
                page_index=int(d["page_index"]),
                annot_type=d.get("annot_type", "note"),
                bbox=d["bbox"],
                content=d.get("content", ""),
                title=d.get("title", "OmniPDF Studio"),
                color=d.get("color", "#fef08a"),
                uri=d.get("uri"),
            ),
        )

    @app.route("/api/sessions/<sid>/annotations/update", methods=["POST"])
    def update_annot_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Update Annotation",
            lambda src, dst: pdf_editor_engine.update_annotation(
                src,
                dst,
                page_index=int(d["page_index"]),
                xref=int(d["xref"]),
                content=d.get("content"),
                bbox=d.get("bbox"),
                color=d.get("color"),
                opacity=float(d["opacity"]) if d.get("opacity") is not None else None,
            ),
        )

    @app.route("/api/sessions/<sid>/annotations/delete", methods=["POST"])
    def delete_annot_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Delete Annotation",
            lambda src, dst: pdf_editor_engine.delete_annotation(
                src, dst, page_index=int(d["page_index"]), xref=int(d["xref"])
            ),
        )

    @app.route("/api/sessions/<sid>/annotations/flatten", methods=["POST"])
    def flatten_annot_route(sid: str):
        d = request.get_json(silent=True) or {}
        return _apply_edit(
            sid,
            "Flatten Forms & Annotations",
            lambda src, dst: pdf_editor_engine.flatten_annotations(
                src, dst, annots=bool(d.get("annots", True)), widgets=bool(d.get("widgets", True))
            ),
        )

    @app.route("/api/sessions/<sid>/widgets/update", methods=["POST"])
    def update_widget_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Update Form Field",
            lambda src, dst: pdf_editor_engine.update_widget_value(
                src, dst, page_index=int(d["page_index"]), xref=int(d["xref"]), value=d["value"]
            ),
        )

    @app.route("/api/sessions/<sid>/pages/reorder", methods=["POST"])
    def reorder_pages_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Reorder Pages",
            lambda src, dst: pdf_editor_engine.reorder_pages(src, dst, [int(i) for i in d["order"]]),
        )

    @app.route("/api/sessions/<sid>/pages/rotate", methods=["POST"])
    def rotate_page_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Rotate Page",
            lambda src, dst: pdf_editor_engine.rotate_page(
                src, dst, page_index=int(d["page_index"]), delta_deg=int(d.get("delta_deg", 90))
            ),
        )

    @app.route("/api/sessions/<sid>/pages/crop", methods=["POST"])
    def crop_page_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Crop Page",
            lambda src, dst: pdf_editor_engine.crop_page(
                src, dst, page_index=int(d["page_index"]), crop_bbox=[float(v) for v in d["bbox"]]
            ),
        )

    @app.route("/api/sessions/<sid>/pages/duplicate", methods=["POST"])
    def duplicate_page_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Duplicate Page",
            lambda src, dst: pdf_editor_engine.duplicate_page(src, dst, page_index=int(d["page_index"])),
        )

    @app.route("/api/sessions/<sid>/pages/delete", methods=["POST"])
    def delete_page_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Delete Page",
            lambda src, dst: pdf_editor_engine.delete_page(src, dst, page_index=int(d["page_index"])),
        )

    @app.route("/api/sessions/<sid>/pages/insert_blank", methods=["POST"])
    def insert_blank_route(sid: str):
        d = request.get_json(silent=True) or {}
        return _apply_edit(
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

    @app.route("/api/sessions/<sid>/pages/merge", methods=["POST"])
    def merge_pdf_route(sid: str):
        if "file" not in request.files:
            raise ValueError("Missing PDF file to merge")
        f = request.files["file"]
        insert_at = int(request.form.get("insert_at", -1))
        tmp_extra = os.path.join(_get_session(sid).work_dir, f"merge_{uuid.uuid4().hex[:8]}.pdf")
        f.save(tmp_extra)
        try:
            return _apply_edit(
                sid,
                f"Merge {os.path.basename(f.filename or 'PDF')}",
                lambda src, dst: pdf_editor_engine.merge_pdf(src, tmp_extra, dst, insert_at=insert_at),
            )
        finally:
            if os.path.exists(tmp_extra):
                try:
                    os.remove(tmp_extra)
                except OSError:
                    pass

    @app.route("/api/sessions/<sid>/pages/extract", methods=["POST"])
    def extract_pages_route(sid: str):
        sess = _get_session(sid)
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

    @app.route("/api/sessions/<sid>/metadata", methods=["POST"])
    def metadata_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Update Metadata",
            lambda src, dst: pdf_editor_engine.update_metadata(src, dst, d),
        )

    @app.route("/api/sessions/<sid>/ocg/toggle", methods=["POST"])
    def ocg_toggle_route(sid: str):
        d = request.get_json(force=True)
        return _apply_edit(
            sid,
            "Toggle Layer Visibility",
            lambda src, dst: pdf_editor_engine.toggle_ocg_layer(
                src, dst, xref=int(d["xref"]), visible=bool(d["visible"])
            ),
        )

    @app.route("/api/sessions/<sid>/ocr", methods=["POST"])
    def ocr_route(sid: str):
        sess = _get_session(sid)
        d = request.get_json(force=True)
        pidx = int(d["page_index"])
        mode = d.get("mode", "preview")
        dpi = int(d.get("dpi", 200))
        if mode == "preview":
            items = ocr_engine.run_ocr_on_page(sess.current_pdf, pidx, dpi=dpi)
            return jsonify({"items": items})
        return _apply_edit(
            sid,
            f"OCR Page {pidx + 1} ({mode})",
            lambda src, dst: ocr_engine.apply_ocr_to_page(src, dst, pidx, mode=mode, dpi=dpi),
        )

    return app
