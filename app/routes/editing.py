"""Text, image, vector, redaction, annotation, form-widget, metadata, and OCG editing routes."""

from __future__ import annotations

import io

from flask import Blueprint, request, send_file

from app import pdf_editor_engine, pdf_inspector
from app.request_helpers import apply_edit, decode_image_payload, get_session_manager

editing_bp = Blueprint("editing", __name__)


@editing_bp.route("/api/sessions/<sid>/images/<int:xref>", methods=["GET"])
def get_image(sid: str, xref: int):
    sess = get_session_manager().get_session(sid)
    with sess.lock:
        raw, mime = pdf_inspector.extract_image_data_uri(sess.current_pdf, xref)
    dl = request.args.get("download") == "1"
    ext = "jpg" if mime == "image/jpeg" else mime.split("/")[-1]
    return send_file(
        io.BytesIO(raw),
        mimetype=mime,
        as_attachment=dl,
        download_name=f"image_{xref}.{ext}",
    )


@editing_bp.route("/api/sessions/<sid>/text/edit", methods=["POST"])
def edit_text_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/text/add", methods=["POST"])
def add_text_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/text/delete", methods=["POST"])
def delete_text_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/images/add", methods=["POST"])
def add_image_route(sid: str):
    if request.content_type and "multipart/form-data" in request.content_type:
        img_bytes = decode_image_payload()
        pidx = int(request.form["page_index"])
        bbox = [float(request.form[k]) for k in ("x0", "y0", "x1", "y1")]
        angle = float(request.form.get("angle", 0.0))
        opacity = float(request.form.get("opacity", 1.0))
    else:
        d = request.get_json(force=True)
        img_bytes = decode_image_payload()
        pidx = int(d["page_index"])
        bbox = [float(v) for v in d["bbox"]]
        angle = float(d.get("angle", 0.0))
        opacity = float(d.get("opacity", 1.0))
    return apply_edit(
        sid,
        "Add Image",
        lambda src, dst: pdf_editor_engine.add_image_element(src, dst, pidx, img_bytes, bbox, angle, opacity),
    )


@editing_bp.route("/api/sessions/<sid>/images/transform", methods=["POST"])
def transform_image_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/images/replace", methods=["POST"])
def replace_image_route(sid: str):
    if request.content_type and "multipart/form-data" in request.content_type:
        img_bytes = decode_image_payload()
        pidx = int(request.form["page_index"])
        old_bbox = [float(request.form[k]) for k in ("x0", "y0", "x1", "y1")]
        old_xref = int(request.form["xref"]) if request.form.get("xref") else None
    else:
        d = request.get_json(force=True)
        img_bytes = decode_image_payload()
        pidx = int(d["page_index"])
        old_bbox = [float(v) for v in d["old_bbox"]]
        old_xref = int(d["xref"]) if d.get("xref") is not None else None
    return apply_edit(
        sid,
        "Replace Image",
        lambda src, dst: pdf_editor_engine.replace_image_element(src, dst, pidx, old_bbox, img_bytes, old_xref),
    )


@editing_bp.route("/api/sessions/<sid>/images/delete", methods=["POST"])
def delete_image_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Delete Image",
        lambda src, dst: pdf_editor_engine.delete_image_element(
            src, dst, page_index=int(d["page_index"]), bbox=d["bbox"], xref=d.get("xref")
        ),
    )


@editing_bp.route("/api/sessions/<sid>/vectors/add", methods=["POST"])
def add_vector_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/vectors/edit", methods=["POST"])
def edit_vector_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/vectors/delete", methods=["POST"])
def delete_vector_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Delete Vector Graphic",
        lambda src, dst: pdf_editor_engine.delete_vector_element(
            src, dst, page_index=int(d["page_index"]), bbox=d["bbox"]
        ),
    )


@editing_bp.route("/api/sessions/<sid>/redact", methods=["POST"])
def redact_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/annotations/add", methods=["POST"])
def add_annot_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/annotations/update", methods=["POST"])
def update_annot_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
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


@editing_bp.route("/api/sessions/<sid>/annotations/delete", methods=["POST"])
def delete_annot_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Delete Annotation",
        lambda src, dst: pdf_editor_engine.delete_annotation(
            src, dst, page_index=int(d["page_index"]), xref=int(d["xref"])
        ),
    )


@editing_bp.route("/api/sessions/<sid>/annotations/flatten", methods=["POST"])
def flatten_annot_route(sid: str):
    d = request.get_json(silent=True) or {}
    return apply_edit(
        sid,
        "Flatten Forms & Annotations",
        lambda src, dst: pdf_editor_engine.flatten_annotations(
            src, dst, annots=bool(d.get("annots", True)), widgets=bool(d.get("widgets", True))
        ),
    )


@editing_bp.route("/api/sessions/<sid>/widgets/update", methods=["POST"])
def update_widget_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Update Form Field",
        lambda src, dst: pdf_editor_engine.update_widget_value(
            src, dst, page_index=int(d["page_index"]), xref=int(d["xref"]), value=d["value"]
        ),
    )


@editing_bp.route("/api/sessions/<sid>/metadata", methods=["POST"])
def metadata_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Update Metadata",
        lambda src, dst: pdf_editor_engine.update_metadata(src, dst, d),
    )


@editing_bp.route("/api/sessions/<sid>/ocg/toggle", methods=["POST"])
def ocg_toggle_route(sid: str):
    d = request.get_json(force=True)
    return apply_edit(
        sid,
        "Toggle Layer Visibility",
        lambda src, dst: pdf_editor_engine.toggle_ocg_layer(
            src, dst, xref=int(d["xref"]), visible=bool(d["visible"])
        ),
    )
