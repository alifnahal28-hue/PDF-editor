"""Comprehensive PDF editing engine: text, images, vector paths, annotations, forms, pages, metadata, and raw stream."""

from __future__ import annotations

import io
import math
import os
import shutil
from typing import Any

import pikepdf
import pymupdf
from PIL import Image, ImageEnhance

from app.pdf_utils import hex_to_rgb01, resolve_font_spec
from app.watermark_engine import _page_rect_to_pdf_rect, remove_watermarks


def _save_doc(doc: pymupdf.Document, out_path: str) -> None:
    doc.save(out_path, deflate=True, garbage=3)


def _to_page_rect(page: pymupdf.Page, bbox: list[float]) -> pymupdf.Rect:
    """Convert display-space [x0, y0, x1, y1] into PyMuPDF unrotated page space."""
    r = pymupdf.Rect(bbox)
    if int(page.rotation) % 360 != 0:
        r = r * page.derotation_matrix
    r.normalize()
    return r


def _to_page_point(page: pymupdf.Page, x: float, y: float) -> pymupdf.Point:
    """Convert display-space (x, y) into PyMuPDF unrotated page space."""
    pt = pymupdf.Point(float(x), float(y))
    if int(page.rotation) % 360 != 0:
        pt = pt * page.derotation_matrix
    return pt


def _extract_image_with_alpha(doc: pymupdf.Document, xref: int) -> bytes:
    """Extract an image xref while preserving its separate /SMask alpha channel if present."""
    extracted = doc.extract_image(xref)
    if not extracted:
        raise ValueError(f"Could not extract image xref {xref}")
    smask_xref = int(extracted.get("smask") or 0)
    if smask_xref > 0:
        base_pix = pymupdf.Pixmap(doc, xref)
        if base_pix.n - base_pix.alpha != 3:
            base_pix = pymupdf.Pixmap(pymupdf.csRGB, base_pix)
        if base_pix.alpha:
            base_pix = pymupdf.Pixmap(base_pix, 0)
        mask_pix = pymupdf.Pixmap(doc, smask_xref)
        return pymupdf.Pixmap(base_pix, mask_pix).tobytes("png")
    if int(extracted.get("colorspace") or 3) > 3:
        pix = pymupdf.Pixmap(doc, xref)
        return pymupdf.Pixmap(pymupdf.csRGB, pix).tobytes("png")
    return extracted["image"]


def _inset_text_redact_rect(bbox: list[float]) -> pymupdf.Rect:
    """Slightly inset a text span bbox so adjacent spans/lines are never accidentally clipped."""
    r = pymupdf.Rect(bbox)
    r.normalize()
    w = r.width
    h = r.height
    dx = min(0.5, w * 0.04)
    dy = min(1.5, h * 0.14)
    if w > 2 * dx:
        r.x0 += dx
        r.x1 -= dx
    if h > 2 * dy:
        r.y0 += dy
        r.y1 -= dy
    return r


def _insert_styled_text(
    page: pymupdf.Page,
    x: float,
    y: float,
    text: str,
    font: str = "helv",
    fontsize: float = 12.0,
    color: str = "#000000",
    bold: bool = False,
    italic: bool = False,
    angle: float = 0.0,
    width: float | None = None,
    height: float | None = None,
    align: str = "left",
    opacity: float = 1.0,
) -> None:
    """Insert single-line or multi-line styled text with automatic Base14/TTF font resolution."""
    code, ttf_path = resolve_font_spec(font, bold=bold, italic=italic)
    rgb = hex_to_rgb01(color)
    align_map = {"left": 0, "center": 1, "right": 2, "justify": 3}
    align_int = align_map.get(align, 0)

    # Prefer Base14 fonts for Latin-1 text (clean spaces, zero font bloat); embed TTF for extended Unicode.
    needs_unicode_ttf = False
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        needs_unicode_ttf = True

    fontname = code
    fontfile = ttf_path if (needs_unicode_ttf and ttf_path) else None
    if fontfile:
        fontname = f"F_{code}"

    # When width is given and angle is near 0 and text contains newlines or explicit width wrapping is needed
    if width and width > 10 and abs(angle) < 0.5 and ("\n" in text or height):
        box_h = max(height or (fontsize * 2.5), fontsize * 1.45 * (text.count("\n") + 2))
        rect = pymupdf.Rect(x, y, x + width, y + box_h)
        rc = page.insert_textbox(
            rect,
            text,
            fontsize=fontsize,
            fontname=fontname,
            fontfile=fontfile,
            color=rgb,
            align=align_int,
            fill_opacity=opacity,
        )
        # If text overflowed the box height, expand bottom once and retry
        if rc < 0:
            rect.y1 = rect.y0 + max(box_h * 2.5, fontsize * 6.0)
            rc = page.insert_textbox(
                rect,
                text,
                fontsize=fontsize,
                fontname=fontname,
                fontfile=fontfile,
                color=rgb,
                align=align_int,
                fill_opacity=opacity,
            )
        if rc >= 0:
            return

    # Baseline positioning: top y -> baseline y + 0.82 * fontsize
    baseline = pymupdf.Point(x, y + fontsize * 0.82)
    lines = text.splitlines() or [text]
    line_step = fontsize * 1.25
    for idx, line in enumerate(lines):
        pt = pymupdf.Point(baseline.x, baseline.y + idx * line_step)
        line_morph = (pt, pymupdf.Matrix(angle)) if abs(angle) > 0.1 else None
        page.insert_text(
            pt,
            line,
            fontsize=fontsize,
            fontname=fontname,
            fontfile=fontfile,
            color=rgb,
            morph=line_morph,
            fill_opacity=opacity,
        )


def edit_text_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    old_bbox: list[float],
    new_text: str,
    new_bbox: list[float] | None = None,
    font: str = "helv",
    fontsize: float = 12.0,
    color: str = "#000000",
    bold: bool = False,
    italic: bool = False,
    angle: float = 0.0,
    align: str = "left",
    old_text: str | None = None,
    old_angle: float = 0.0,
    cover_bg: str | None = None,
) -> dict[str, Any]:
    """Replace or edit an existing text span cleanly in-place (preserving background graphics/images)."""
    # If original span was diagonal/rotated and exact text is provided, use stream removal first
    # so we don't redact horizontal text inside the axis-aligned bounding box.
    working_in = pdf_path
    tmp_path = None
    if abs(old_angle) > 2.5 and old_text:
        tmp_path = out_path + ".tmp_stream.pdf"
        res = remove_watermarks(
            pdf_path,
            tmp_path,
            {"pages": [page_index], "text_exact": [old_text]},
        )
        if res.get("removed_ops", 0) > 0:
            working_in = tmp_path

    try:
        with pymupdf.open(working_in) as doc:
            page = doc[page_index]
            if working_in == pdf_path:
                fill_rgb = hex_to_rgb01(cover_bg) if cover_bg else None
                page_old_rect = _to_page_rect(page, old_bbox)
                redact_rect = _inset_text_redact_rect([page_old_rect.x0, page_old_rect.y0, page_old_rect.x1, page_old_rect.y1])
                page.add_redact_annot(redact_rect, fill=fill_rgb)
                page.apply_redactions(
                    images=pymupdf.PDF_REDACT_IMAGE_NONE,
                    graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    text=pymupdf.PDF_REDACT_TEXT_REMOVE,
                )

            target_box = new_bbox if new_bbox else old_bbox
            page_target = _to_page_rect(page, target_box)
            explicit_wider = (
                new_bbox is not None
                and (float(new_bbox[2]) - float(new_bbox[0])) > (float(old_bbox[2]) - float(old_bbox[0])) + 4.0
            )
            if new_text:
                _insert_styled_text(
                    page,
                    x=float(page_target.x0),
                    y=float(page_target.y0),
                    text=new_text,
                    font=font,
                    fontsize=float(fontsize),
                    color=color,
                    bold=bold,
                    italic=italic,
                    angle=float(angle),
                    width=max(20.0, float(page_target.width)) if ("\n" in new_text and explicit_wider) else None,
                    height=float(page_target.height) if ("\n" in new_text and explicit_wider) else None,
                    align=align,
                )
            _save_doc(doc, out_path)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    return {"ok": True}


def add_text_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    x: float,
    y: float,
    text: str,
    font: str = "helv",
    fontsize: float = 14.0,
    color: str = "#000000",
    bold: bool = False,
    italic: bool = False,
    angle: float = 0.0,
    width: float | None = None,
    align: str = "left",
    opacity: float = 1.0,
) -> dict[str, Any]:
    """Insert a new text block anywhere on the page."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        pt = _to_page_point(page, x, y)
        _insert_styled_text(
            page,
            x=float(pt.x),
            y=float(pt.y),
            text=text,
            font=font,
            fontsize=float(fontsize),
            color=color,
            bold=bold,
            italic=italic,
            angle=float(angle),
            width=float(width) if width else None,
            align=align,
            opacity=float(opacity),
        )
        _save_doc(doc, out_path)
    return {"ok": True}


def delete_text_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    bbox: list[float],
    exact_text: str | None = None,
    angle: float = 0.0,
) -> dict[str, Any]:
    """Delete a text span cleanly."""
    if abs(angle) > 2.5 and exact_text:
        res = remove_watermarks(pdf_path, out_path, {"pages": [page_index], "text_exact": [exact_text]})
        if res.get("removed_ops", 0) > 0:
            return {"ok": True, "method": "stream"}

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        page_rect = _to_page_rect(page, bbox)
        page.add_redact_annot(_inset_text_redact_rect([page_rect.x0, page_rect.y0, page_rect.x1, page_rect.y1]), fill=None)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        _save_doc(doc, out_path)
    return {"ok": True, "method": "redact"}


def add_image_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    image_bytes: bytes,
    bbox: list[float],
    angle: float = 0.0,
    opacity: float = 1.0,
) -> dict[str, Any]:
    """Place a raster image onto the page with optional rotation and opacity."""
    processed = _process_image_bytes(image_bytes, opacity=opacity)
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        rect = _to_page_rect(page, bbox)
        rotate_int = int(round(angle)) % 360
        if rotate_int in (0, 90, 180, 270):
            page.insert_image(rect, stream=processed, rotate=rotate_int, keep_proportion=False)
        else:
            # Rotate via Pillow so arbitrary angles work cleanly
            rotated_bytes = _process_image_bytes(processed, rotate_deg=-angle)
            page.insert_image(rect, stream=rotated_bytes, keep_proportion=False)
        _save_doc(doc, out_path)
    return {"ok": True}


def _process_image_bytes(
    image_bytes: bytes,
    flip_h: bool = False,
    flip_v: bool = False,
    rotate_deg: float = 0.0,
    opacity: float = 1.0,
    brightness: float = 1.0,
    contrast: float = 1.0,
    grayscale: bool = False,
) -> bytes:
    """Apply Pillow transformations to image bytes and return PNG bytes if modified."""
    needs_edit = (
        flip_h
        or flip_v
        or abs(rotate_deg) > 0.1
        or opacity < 0.999
        or abs(brightness - 1.0) > 0.01
        or abs(contrast - 1.0) > 0.01
        or grayscale
    )
    if not needs_edit:
        return image_bytes

    img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    if flip_h:
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    if flip_v:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    if grayscale:
        r, g, b, a = img.split()
        lum = Image.merge("RGB", (r, g, b)).convert("L")
        img = Image.merge("RGBA", (lum, lum, lum, a))
    if abs(brightness - 1.0) > 0.01:
        rgb = ImageEnhance.Brightness(img.convert("RGB")).enhance(brightness)
        img = Image.merge("RGBA", (*rgb.split(), img.split()[3]))
    if abs(contrast - 1.0) > 0.01:
        rgb = ImageEnhance.Contrast(img.convert("RGB")).enhance(contrast)
        img = Image.merge("RGBA", (*rgb.split(), img.split()[3]))
    if opacity < 0.999:
        r, g, b, a = img.split()
        a = a.point(lambda p: int(round(p * max(0.0, min(1.0, opacity)))))
        img = Image.merge("RGBA", (r, g, b, a))
    if abs(rotate_deg) > 0.1:
        img = img.rotate(rotate_deg, expand=True, resample=Image.BICUBIC)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def delete_image_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    bbox: list[float],
    xref: int | None = None,
) -> dict[str, Any]:
    """Delete a specific image placement on the page using stream `/Do` removal with redaction fallback."""
    with pymupdf.open(pdf_path) as doc:
        pg = doc[page_index]
        page_rect = _to_page_rect(pg, bbox)
        pdf_rect = _page_rect_to_pdf_rect(pg, [page_rect.x0, page_rect.y0, page_rect.x1, page_rect.y1])

    from app.watermark_engine import StreamFilterRules, _filter_content_instructions

    removed_ops = 0
    with pikepdf.open(pdf_path) as pdf:
        page = pdf.pages[page_index]
        res = page.get("/Resources")
        rules = StreamFilterRules(remove_image_rects_pdf=[pdf_rect])
        insts = pikepdf.parse_content_stream(page)
        filtered, removed_ops = _filter_content_instructions(insts, res, rules, set(), pdf)
        if removed_ops > 0:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(filtered))
            pdf.remove_unreferenced_resources()
            pdf.save(out_path)
            return {"ok": True, "method": "stream", "removed_ops": removed_ops}

    # Fallback if image was nested inside an XObject or inline image
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        r = _to_page_rect(page, bbox)
        page.add_redact_annot(r, fill=None)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
            text=pymupdf.PDF_REDACT_TEXT_NONE,
        )
        _save_doc(doc, out_path)
    return {"ok": True, "method": "redact"}


def transform_image_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    xref: int,
    old_bbox: list[float],
    new_bbox: list[float],
    angle: float = 0.0,
    opacity: float = 1.0,
    flip_h: bool = False,
    flip_v: bool = False,
    brightness: float = 1.0,
    contrast: float = 1.0,
    grayscale: bool = False,
) -> dict[str, Any]:
    """Move, resize, rotate, adjust opacity/color, or flip an existing PDF image."""
    with pymupdf.open(pdf_path) as doc:
        img_bytes = _extract_image_with_alpha(doc, xref)

    edited_bytes = _process_image_bytes(
        img_bytes,
        flip_h=flip_h,
        flip_v=flip_v,
        rotate_deg=0.0,
        opacity=opacity,
        brightness=brightness,
        contrast=contrast,
        grayscale=grayscale,
    )
    tmp = out_path + ".img_del.pdf"
    try:
        delete_image_element(pdf_path, tmp, page_index, old_bbox, xref=xref)
        add_image_element(tmp, out_path, page_index, edited_bytes, new_bbox, angle=angle, opacity=1.0)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"ok": True}


def replace_image_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    old_bbox: list[float],
    new_image_bytes: bytes,
    old_xref: int | None = None,
) -> dict[str, Any]:
    """Replace an existing image in place with a newly uploaded image."""
    tmp = out_path + ".img_rep.pdf"
    try:
        delete_image_element(pdf_path, tmp, page_index, old_bbox, xref=old_xref)
        add_image_element(tmp, out_path, page_index, new_image_bytes, old_bbox)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"ok": True}


def delete_vector_element(pdf_path: str, out_path: str, page_index: int, bbox: list[float]) -> dict[str, Any]:
    """Remove a vector path/drawing cleanly without touching text or images."""
    with pymupdf.open(pdf_path) as doc:
        pg = doc[page_index]
        page_rect = _to_page_rect(pg, bbox)
        pdf_rect = _page_rect_to_pdf_rect(pg, [page_rect.x0, page_rect.y0, page_rect.x1, page_rect.y1])

    from app.watermark_engine import StreamFilterRules, _filter_content_instructions

    with pikepdf.open(pdf_path) as pdf:
        page = pdf.pages[page_index]
        res = page.get("/Resources")
        rules = StreamFilterRules(remove_region_pdf_rects=[pdf_rect], remove_region_text=False)
        insts = pikepdf.parse_content_stream(page)
        filtered, removed_ops = _filter_content_instructions(insts, res, rules, set(), pdf)
        if removed_ops > 0:
            page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(filtered))
            pdf.save(out_path)
            return {"ok": True, "method": "stream", "removed_ops": removed_ops}

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        r = _to_page_rect(page, bbox)
        # Slightly expand by 0.5pt to capture stroke bounding box cleanly
        r = pymupdf.Rect(r.x0 - 0.5, r.y0 - 0.5, r.x1 + 0.5, r.y1 + 0.5)
        page.add_redact_annot(r, fill=None)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
            text=pymupdf.PDF_REDACT_TEXT_NONE,
        )
        _save_doc(doc, out_path)
    return {"ok": True, "method": "redact"}


def edit_vector_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    drawing_index: int,
    old_bbox: list[float],
    new_bbox: list[float] | None = None,
    stroke_color: str | None = None,
    fill_color: str | None = None,
    stroke_width: float | None = None,
    opacity: float | None = None,
) -> dict[str, Any]:
    """Replay an existing vector drawing with updated position, size, colors, stroke width, or opacity."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        drawings = page.get_drawings()
        if drawing_index < 0 or drawing_index >= len(drawings):
            raise IndexError(f"Drawing index {drawing_index} out of range")
        drw = dict(drawings[drawing_index])
        ob = _to_page_rect(page, old_bbox)
        nb = _to_page_rect(page, new_bbox) if new_bbox else ob

    # Compute transform from old_bbox to new_bbox
    sx = (nb.width / ob.width) if ob.width > 0.01 else 1.0
    sy = (nb.height / ob.height) if ob.height > 0.01 else 1.0

    def tx_pt(p: pymupdf.Point) -> pymupdf.Point:
        return pymupdf.Point(nb.x0 + (p.x - ob.x0) * sx, nb.y0 + (p.y - ob.y0) * sy)

    tmp = out_path + ".vec_edit.pdf"
    try:
        delete_vector_element(pdf_path, tmp, page_index, old_bbox)
        with pymupdf.open(tmp) as doc:
            page = doc[page_index]
            shape = page.new_shape()
            for item in drw.get("items", []):
                op = item[0]
                if op == "l":
                    shape.draw_line(tx_pt(item[1]), tx_pt(item[2]))
                elif op == "c":
                    shape.draw_bezier(tx_pt(item[1]), tx_pt(item[2]), tx_pt(item[3]), tx_pt(item[4]))
                elif op == "re":
                    r = item[1]
                    nr = pymupdf.Rect(tx_pt(pymupdf.Point(r.x0, r.y0)), tx_pt(pymupdf.Point(r.x1, r.y1)))
                    shape.draw_rect(nr)
                elif op == "qu":
                    q = item[1]
                    shape.draw_quad(pymupdf.Quad(tx_pt(q.ul), tx_pt(q.ur), tx_pt(q.ll), tx_pt(q.lr)))

            s_rgb = hex_to_rgb01(stroke_color) if stroke_color else drw.get("color")
            f_rgb = hex_to_rgb01(fill_color) if fill_color else drw.get("fill")
            if stroke_color == "none":
                s_rgb = None
            if fill_color == "none":
                f_rgb = None
            width_val = float(stroke_width) if stroke_width is not None else (float(drw["width"]) if drw.get("width") is not None else 1.0)
            raw_op = drw.get("fill_opacity")
            if raw_op is None:
                raw_op = drw.get("stroke_opacity")
            op_val = float(opacity) if opacity is not None else (float(raw_op) if raw_op is not None else 1.0)

            shape.finish(
                color=s_rgb,
                fill=f_rgb,
                width=width_val,
                closePath=bool(drw.get("closePath", False)),
                even_odd=bool(drw.get("even_odd", False)),
                fill_opacity=op_val,
                stroke_opacity=op_val,
            )
            shape.commit()
            _save_doc(doc, out_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return {"ok": True}


def add_shape_element(
    pdf_path: str,
    out_path: str,
    page_index: int,
    shape_type: str,
    bbox: list[float] | None = None,
    stroke_color: str = "#2563eb",
    fill_color: str | None = None,
    stroke_width: float = 2.0,
    opacity: float = 1.0,
    points: list[list[float]] | None = None,
) -> dict[str, Any]:
    """Add vector shapes: rect, circle, line, arrow, highlight, or freehand ink path."""
    s_rgb = hex_to_rgb01(stroke_color) if stroke_color and stroke_color != "none" else None
    f_rgb = hex_to_rgb01(fill_color) if fill_color and fill_color != "none" else None

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        shape = page.new_shape()

        if shape_type == "rect" and bbox:
            r = _to_page_rect(page, bbox)
            shape.draw_rect(r)
        elif shape_type == "highlight" and bbox:
            r = _to_page_rect(page, bbox)
            s_rgb = None
            f_rgb = hex_to_rgb01(fill_color or "#fde047")
            opacity = min(opacity, 0.42)
            shape.draw_rect(r)
        elif shape_type == "circle" and bbox:
            r = _to_page_rect(page, bbox)
            shape.draw_oval(r)
        elif shape_type in ("line", "arrow") and points and len(points) >= 2:
            p1 = _to_page_point(page, points[0][0], points[0][1])
            p2 = _to_page_point(page, points[-1][0], points[-1][1])
            shape.draw_line(p1, p2)
            if shape_type == "arrow":
                dx, dy = p2.x - p1.x, p2.y - p1.y
                length = math.hypot(dx, dy)
                if length > 1.0:
                    ang = math.atan2(dy, dx)
                    head_len = max(8.0, min(18.0, stroke_width * 4.5))
                    for delta in (2.6, -2.6):
                        hx = p2.x + head_len * math.cos(ang + delta)
                        hy = p2.y + head_len * math.sin(ang + delta)
                        shape.draw_line(p2, pymupdf.Point(hx, hy))
            f_rgb = None
        elif shape_type == "ink" and points and len(points) >= 2:
            pts = [_to_page_point(page, p[0], p[1]) for p in points]
            shape.draw_polyline(pts)
            f_rgb = None
        elif bbox:
            r = _to_page_rect(page, bbox)
            shape.draw_rect(r)

        shape.finish(
            color=s_rgb,
            fill=f_rgb,
            width=float(stroke_width),
            fill_opacity=float(opacity),
            stroke_opacity=float(opacity),
        )
        shape.commit()
        _save_doc(doc, out_path)
    return {"ok": True}


def apply_redact_box(
    pdf_path: str,
    out_path: str,
    page_index: int,
    bbox: list[float],
    fill_color: str = "#000000",
) -> dict[str, Any]:
    """Permanently redact all text, graphics, and overlapping image pixels inside bbox."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        r = _to_page_rect(page, bbox)
        fill_rgb = None if fill_color == "none" else hex_to_rgb01(fill_color)
        page.add_redact_annot(r, fill=fill_rgb)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
            graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
            text=pymupdf.PDF_REDACT_TEXT_REMOVE,
        )
        _save_doc(doc, out_path)
    return {"ok": True}


def add_annotation(
    pdf_path: str,
    out_path: str,
    page_index: int,
    annot_type: str,
    bbox: list[float],
    content: str = "",
    title: str = "OmniPDF Studio",
    color: str = "#fef08a",
    uri: str | None = None,
) -> dict[str, Any]:
    """Add a PDF annotation (note/text, highlight, freetext, link, stamp)."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        r = _to_page_rect(page, bbox)
        rgb = hex_to_rgb01(color)
        atype = annot_type.lower()

        if atype in ("note", "text"):
            ann = page.add_text_annot(pymupdf.Point(r.x0, r.y0), content or "Note")
            ann.set_info(title=title, content=content)
            ann.set_colors(stroke=rgb)
            ann.update()
        elif atype == "highlight":
            ann = page.add_highlight_annot(r)
            ann.set_colors(stroke=rgb)
            if content:
                ann.set_info(title=title, content=content)
            ann.update()
        elif atype == "freetext":
            ann = page.add_freetext_annot(r, content or "Annotation", fontsize=11, text_color=(0, 0, 0), fill_color=rgb)
            ann.update()
        elif atype == "link" and uri:
            page.insert_link({"kind": pymupdf.LINK_URI, "from": r, "uri": uri})
        elif atype == "stamp":
            ann = page.add_stamp_annot(r, stamp=0)
            if content:
                ann.set_info(title=title, content=content)
            ann.update()

        _save_doc(doc, out_path)
    return {"ok": True}


def update_annotation(
    pdf_path: str,
    out_path: str,
    page_index: int,
    xref: int,
    content: str | None = None,
    bbox: list[float] | None = None,
    color: str | None = None,
    opacity: float | None = None,
) -> dict[str, Any]:
    """Modify an existing annotation's content, rect, color, or opacity."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        target = None
        for ann in page.annots() or []:
            if int(ann.xref) == int(xref):
                target = ann
                break
        if target is None:
            raise ValueError(f"Annotation xref {xref} not found on page {page_index}")
        if content is not None:
            info = dict(target.info or {})
            info["content"] = content
            target.set_info(info)
        if bbox is not None:
            target.set_rect(_to_page_rect(page, bbox))
        if color is not None:
            target.set_colors(stroke=hex_to_rgb01(color))
        if opacity is not None:
            target.set_opacity(float(opacity))
        target.update()
        _save_doc(doc, out_path)
    return {"ok": True}


def delete_annotation(pdf_path: str, out_path: str, page_index: int, xref: int) -> dict[str, Any]:
    """Delete an annotation by xref."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        for ann in page.annots() or []:
            if int(ann.xref) == int(xref):
                page.delete_annot(ann)
                break
        _save_doc(doc, out_path)
    return {"ok": True}


def update_widget_value(
    pdf_path: str,
    out_path: str,
    page_index: int,
    xref: int,
    value: Any,
) -> dict[str, Any]:
    """Update an interactive PDF form field (text, checkbox, radio, choice)."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        found = False
        for wid in page.widgets() or []:
            if int(wid.xref) == int(xref):
                wid.field_value = value
                wid.update()
                found = True
                break
        if not found:
            raise ValueError(f"Form widget xref {xref} not found on page {page_index}")
        _save_doc(doc, out_path)
    return {"ok": True}


def flatten_annotations(pdf_path: str, out_path: str, annots: bool = True, widgets: bool = True) -> dict[str, Any]:
    """Bake annotations and/or interactive form fields into permanent page content."""
    with pymupdf.open(pdf_path) as doc:
        doc.bake(annots=annots, widgets=widgets)
        _save_doc(doc, out_path)
    return {"ok": True}


def reorder_pages(pdf_path: str, out_path: str, new_order: list[int]) -> dict[str, Any]:
    """Reorder, duplicate, or subset pages according to `new_order` indices."""
    with pymupdf.open(pdf_path) as doc:
        doc.select(new_order)
        _save_doc(doc, out_path)
    return {"ok": True}


def rotate_page(pdf_path: str, out_path: str, page_index: int, delta_deg: int = 90) -> dict[str, Any]:
    """Rotate a page by multiples of 90 degrees."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        page.set_rotation((page.rotation + int(delta_deg)) % 360)
        _save_doc(doc, out_path)
    return {"ok": True}


def crop_page(pdf_path: str, out_path: str, page_index: int, crop_bbox: list[float]) -> dict[str, Any]:
    """Set page CropBox using display-space top-left coordinates [x0, y0, x1, y1]."""
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        r_unrot = _to_page_rect(page, crop_bbox)
        cb = page.cropbox
        r = pymupdf.Rect(r_unrot.x0 + cb.x0, r_unrot.y0 + cb.y0, r_unrot.x1 + cb.x0, r_unrot.y1 + cb.y0)
        # Intersect with mediabox to keep valid PDF CropBox
        r = r & page.mediabox
        if r.is_empty or r.width < 10 or r.height < 10:
            raise ValueError("Crop rectangle is empty or too small")
        page.set_cropbox(r)
        _save_doc(doc, out_path)
    return {"ok": True}


def duplicate_page(pdf_path: str, out_path: str, page_index: int) -> dict[str, Any]:
    """Duplicate page_index immediately after itself."""
    with pymupdf.open(pdf_path) as doc:
        doc.fullcopy_page(page_index, page_index + 1)
        _save_doc(doc, out_path)
    return {"ok": True}


def delete_page(pdf_path: str, out_path: str, page_index: int) -> dict[str, Any]:
    """Delete a page (refuses to delete the last remaining page)."""
    with pymupdf.open(pdf_path) as doc:
        if len(doc) <= 1:
            raise ValueError("Cannot delete the only remaining page")
        doc.delete_page(page_index)
        _save_doc(doc, out_path)
    return {"ok": True}


def insert_blank_page(
    pdf_path: str,
    out_path: str,
    insert_at: int = -1,
    width: float = 595.0,
    height: float = 842.0,
) -> dict[str, Any]:
    """Insert a blank page at `insert_at` (-1 appends at end)."""
    with pymupdf.open(pdf_path) as doc:
        pno = len(doc) if insert_at < 0 or insert_at > len(doc) else insert_at
        doc.new_page(pno=pno, width=float(width), height=float(height))
        _save_doc(doc, out_path)
    return {"ok": True}


def merge_pdf(pdf_path: str, extra_pdf_path: str, out_path: str, insert_at: int = -1) -> dict[str, Any]:
    """Merge all pages from `extra_pdf_path` into `pdf_path`."""
    with pymupdf.open(pdf_path) as doc, pymupdf.open(extra_pdf_path) as extra:
        start_at = len(doc) if insert_at < 0 or insert_at > len(doc) else insert_at
        doc.insert_pdf(extra, start_at=start_at)
        _save_doc(doc, out_path)
    return {"ok": True}


def extract_pages(pdf_path: str, out_path: str, page_indices: list[int]) -> dict[str, Any]:
    """Export only the selected page indices into a new PDF file."""
    with pymupdf.open(pdf_path) as doc:
        new_doc = pymupdf.open()
        for idx in page_indices:
            new_doc.insert_pdf(doc, from_page=idx, to_page=idx)
        _save_doc(new_doc, out_path)
        new_doc.close()
    return {"ok": True}


def update_metadata(pdf_path: str, out_path: str, metadata: dict[str, str]) -> dict[str, Any]:
    """Update PDF document metadata fields."""
    allowed = {"title", "author", "subject", "keywords", "creator", "producer"}
    with pymupdf.open(pdf_path) as doc:
        cur = dict(doc.metadata or {})
        for k, v in metadata.items():
            if k in allowed:
                cur[k] = str(v)
        doc.set_metadata(cur)
        _save_doc(doc, out_path)
    return {"ok": True}


def toggle_ocg_layer(pdf_path: str, out_path: str, xref: int, visible: bool) -> dict[str, Any]:
    """Toggle an Optional Content Group (layer) visibility flag."""
    with pymupdf.open(pdf_path) as doc:
        doc.set_ocg(int(xref), on=bool(visible))
        _save_doc(doc, out_path)
    return {"ok": True}


def update_raw_stream(pdf_path: str, out_path: str, page_index: int, stream_text: str) -> dict[str, Any]:
    """Validate and replace a page's raw decompressed PDF content stream."""
    raw_bytes = stream_text.encode("latin-1", errors="replace")
    # Validate syntax before committing
    with pikepdf.open(pdf_path) as pdf:
        try:
            tmp_stream = pdf.make_stream(raw_bytes)
            insts = pikepdf.parse_content_stream(tmp_stream)
            normalized_bytes = pikepdf.unparse_content_stream(insts)
        except Exception as exc:
            raise ValueError("Invalid PDF content stream syntax.") from exc
        pdf.pages[page_index].Contents = pdf.make_stream(normalized_bytes)
        pdf.save(out_path)
    return {"ok": True, "instruction_count": len(insts)}


def create_blank_pdf(out_path: str, width: float = 595.0, height: float = 842.0) -> None:
    """Create a fresh single-page blank PDF."""
    doc = pymupdf.open()
    doc.new_page(width=width, height=height)
    _save_doc(doc, out_path)
    doc.close()
