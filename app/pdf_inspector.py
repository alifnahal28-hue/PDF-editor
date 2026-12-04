"""Inspect every PDF structure and visual element (text, images, vectors, XObjects, OCGs, annotations, forms, stream)."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import threading
from collections import OrderedDict
from typing import Any

import pikepdf
import pymupdf

from app.pdf_utils import int_color_to_hex, matrix_angle_deg, rgb_tuple_to_hex

_CACHE_LOCK = threading.Lock()
_DOC_CACHE: OrderedDict[tuple[str, float, int], dict[str, Any]] = OrderedDict()
_PAGE_CACHE: OrderedDict[tuple[str, float, int, int], dict[str, Any]] = OrderedDict()
_RENDER_CACHE: OrderedDict[tuple[str, float, int, int, float], bytes] = OrderedDict()


def _file_sig(pdf_path: str) -> tuple[str, float, int]:
    st = os.stat(pdf_path)
    return (os.path.abspath(pdf_path), round(st.st_mtime, 4), int(st.st_size))


def _lru_get(cache: OrderedDict, key: Any) -> Any:
    with _CACHE_LOCK:
        val = cache.get(key)
        if val is not None:
            cache.move_to_end(key)
        return val


def _lru_put(cache: OrderedDict, key: Any, val: Any, max_items: int) -> None:
    with _CACHE_LOCK:
        cache[key] = val
        cache.move_to_end(key)
        while len(cache) > max_items:
            cache.popitem(last=False)


def _safe_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _rect_to_list(rect: Any, rot_mat: pymupdf.Matrix | None = None) -> list[float]:
    if rect is None:
        return [0.0, 0.0, 0.0, 0.0]
    r = pymupdf.Rect(rect)
    if rot_mat is not None:
        r = r * rot_mat
    r.normalize()
    return [round(float(r.x0), 2), round(float(r.y0), 2), round(float(r.x1), 2), round(float(r.y1), 2)]


def _drawing_items_to_svg_path(items: list[tuple]) -> str:
    """Convert PyMuPDF drawing path items into a compact SVG path string."""
    parts: list[str] = []
    last_pt: tuple[float, float] | None = None
    for item in items:
        op = item[0]
        if op == "l":
            p1, p2 = item[1], item[2]
            if last_pt is None or abs(last_pt[0] - p1.x) > 0.05 or abs(last_pt[1] - p1.y) > 0.05:
                parts.append(f"M {p1.x:.2f} {p1.y:.2f}")
            parts.append(f"L {p2.x:.2f} {p2.y:.2f}")
            last_pt = (p2.x, p2.y)
        elif op == "c":
            p1, p2, p3, p4 = item[1], item[2], item[3], item[4]
            if last_pt is None or abs(last_pt[0] - p1.x) > 0.05 or abs(last_pt[1] - p1.y) > 0.05:
                parts.append(f"M {p1.x:.2f} {p1.y:.2f}")
            parts.append(f"C {p2.x:.2f} {p2.y:.2f} {p3.x:.2f} {p3.y:.2f} {p4.x:.2f} {p4.y:.2f}")
            last_pt = (p4.x, p4.y)
        elif op == "re":
            r = item[1]
            parts.append(f"M {r.x0:.2f} {r.y0:.2f} H {r.x1:.2f} V {r.y1:.2f} H {r.x0:.2f} Z")
            last_pt = None
        elif op == "qu":
            q = item[1]
            parts.append(
                f"M {q.ul.x:.2f} {q.ul.y:.2f} L {q.ur.x:.2f} {q.ur.y:.2f} "
                f"L {q.lr.x:.2f} {q.lr.y:.2f} L {q.ll.x:.2f} {q.ll.y:.2f} Z"
            )
            last_pt = None
    return " ".join(parts)


def _extract_xobject_text_preview(xobj: pikepdf.Stream, max_len: int = 120) -> str:
    """Quickly extract readable string literals inside a Form XObject content stream."""
    try:
        insts = pikepdf.parse_content_stream(xobj)
    except Exception:
        return ""
    texts: list[str] = []
    for inst in insts:
        op = str(inst.operator)
        if op in ("Tj", "'", '"') and inst.operands:
            try:
                texts.append(str(inst.operands[-1]))
            except Exception:
                pass
        elif op == "TJ" and inst.operands and isinstance(inst.operands[0], pikepdf.Array):
            buf = []
            for el in inst.operands[0]:
                if isinstance(el, pikepdf.String):
                    buf.append(str(el))
            if buf:
                texts.append("".join(buf))
    joined = " ".join(t.strip() for t in texts if t.strip())
    return joined[:max_len]


def _collect_page_xobjects(pike_page: pikepdf.Page) -> list[dict[str, Any]]:
    """Collect Form and Image XObjects declared in a pikepdf page's Resources."""
    res = pike_page.get("/Resources")
    if not res or "/XObject" not in res:
        return []
    xobjs = res["/XObject"]
    items: list[dict[str, Any]] = []
    for name_obj, ref in xobjs.items():
        name = str(name_obj)
        objgen = f"{ref.objgen[0]}:{ref.objgen[1]}" if hasattr(ref, "objgen") else name
        subtype = str(ref.get("/Subtype", ""))
        entry: dict[str, Any] = {
            "name": name,
            "objgen": objgen,
            "subtype": subtype,
        }
        if subtype == "/Form":
            bbox = ref.get("/BBox")
            entry["bbox"] = [round(float(v), 2) for v in bbox] if bbox else None
            entry["text_preview"] = _extract_xobject_text_preview(ref)
        elif subtype == "/Image":
            entry["width"] = int(ref.get("/Width", 0))
            entry["height"] = int(ref.get("/Height", 0))
        items.append(entry)
    return items


def inspect_document(pdf_path: str, include_xobjects: bool = True) -> dict[str, Any]:
    """Inspect document-wide metadata, pages, OCG layers, and XObject/image repetition (cached)."""
    sig = _file_sig(pdf_path)
    cache_key = (sig[0], sig[1], sig[2], include_xobjects)
    cached = _lru_get(_DOC_CACHE, cache_key)
    if cached is not None:
        return cached

    with pymupdf.open(pdf_path) as doc:
        meta = dict(doc.metadata or {})
        ocgs_raw = doc.get_ocgs() or {}
        ocgs = [
            {
                "xref": int(xref),
                "name": info.get("name", f"Layer {xref}"),
                "intent": info.get("intent", ""),
                "on": bool(info.get("on", True)),
            }
            for xref, info in ocgs_raw.items()
        ]
        pages_summary = []
        image_page_map: dict[int, set[int]] = {}
        for idx, page in enumerate(doc):
            rect = page.rect
            pages_summary.append(
                {
                    "index": idx,
                    "width": round(float(rect.width), 2),
                    "height": round(float(rect.height), 2),
                    "rotation": int(page.rotation),
                }
            )
            for img in page.get_images(full=True):
                xref = int(img[0])
                if xref > 0:
                    image_page_map.setdefault(xref, set()).add(idx)

        doc_info: dict[str, Any] = {
            "page_count": len(doc),
            "is_encrypted": bool(doc.is_encrypted),
            "metadata": {k: _safe_str(v) for k, v in meta.items()},
            "ocgs": ocgs,
            "pages": pages_summary,
            "repeated_image_xrefs": {
                str(xref): sorted(list(pidxs))
                for xref, pidxs in image_page_map.items()
                if len(pidxs) > 1
            },
        }

    if include_xobjects:
        with pikepdf.open(pdf_path) as pdf:
            xobj_pages: dict[str, dict[str, Any]] = {}
            for idx, p in enumerate(pdf.pages):
                for xo in _collect_page_xobjects(p):
                    key = xo["objgen"]
                    rec = xobj_pages.setdefault(
                        key,
                        {
                            "objgen": key,
                            "names": set(),
                            "subtype": xo["subtype"],
                            "text_preview": xo.get("text_preview", ""),
                            "pages": [],
                        },
                    )
                    rec["names"].add(xo["name"])
                    if idx not in rec["pages"]:
                        rec["pages"].append(idx)
            doc_info["xobjects"] = [
                {
                    "objgen": rec["objgen"],
                    "names": sorted(rec["names"]),
                    "subtype": rec["subtype"],
                    "text_preview": rec["text_preview"],
                    "pages": rec["pages"],
                }
                for rec in xobj_pages.values()
            ]
            doc_info["pdf_version"] = str(pdf.pdf_version)

    _lru_put(_DOC_CACHE, cache_key, doc_info, max_items=32)
    return doc_info


def inspect_page(pdf_path: str, page_index: int) -> dict[str, Any]:
    """Inspect every visible & structural element on a single PDF page (cached)."""
    sig = _file_sig(pdf_path)
    page_cache_key = (sig[0], sig[1], sig[2], page_index)
    cached_page = _lru_get(_PAGE_CACHE, page_cache_key)
    if cached_page is not None:
        return cached_page

    doc_info = inspect_document(pdf_path, include_xobjects=False)
    repeated_imgs = doc_info.get("repeated_image_xrefs", {})

    with pymupdf.open(pdf_path) as doc:
        if page_index < 0 or page_index >= len(doc):
            raise IndexError(f"Page index {page_index} out of range (0..{len(doc) - 1})")
        page = doc[page_index]
        rect = page.rect
        rot_mat = page.rotation_matrix if int(page.rotation) % 360 != 0 else None

        # 1. Text blocks / lines / spans
        text_dict = page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
        text_spans: list[dict[str, Any]] = []
        for bi, block in enumerate(text_dict.get("blocks", [])):
            if block.get("type", 0) != 0:
                continue
            for li, line in enumerate(block.get("lines", [])):
                dir_vec = line.get("dir", (1.0, 0.0))
                angle = matrix_angle_deg(float(dir_vec[0]), -float(dir_vec[1]))
                wmode = int(line.get("wmode", 0))
                for si, span in enumerate(line.get("spans", [])):
                    txt = span.get("text", "")
                    if not txt or not txt.strip():
                        continue
                    flags = int(span.get("flags", 0))
                    font_name = _safe_str(span.get("font", "helv"))
                    bold = bool(flags & 16) or ("bold" in font_name.lower())
                    italic = bool(flags & 2) or ("italic" in font_name.lower() or "oblique" in font_name.lower())
                    bbox = _rect_to_list(span.get("bbox"), rot_mat)
                    origin_raw = span.get("origin", (bbox[0], bbox[3]))
                    origin_pt = pymupdf.Point(float(origin_raw[0]), float(origin_raw[1]))
                    if rot_mat is not None:
                        origin_pt = origin_pt * rot_mat
                    sig_src = f"{txt}|{font_name}|{round(float(span.get('size', 12)), 2)}|{bbox}"
                    sig = hashlib.sha1(sig_src.encode("utf-8", "ignore")).hexdigest()[:12]
                    text_spans.append(
                        {
                            "id": f"txt_{page_index}_{bi}_{li}_{si}",
                            "sig": sig,
                            "block_index": bi,
                            "line_index": li,
                            "span_index": si,
                            "text": txt,
                            "bbox": bbox,
                            "origin": [round(float(origin_pt.x), 2), round(float(origin_pt.y), 2)],
                            "size": round(float(span.get("size", 12.0)), 2),
                            "font": font_name,
                            "color": int_color_to_hex(span.get("color")),
                            "flags": flags,
                            "bold": bold,
                            "italic": italic,
                            "angle": angle,
                            "wmode": wmode,
                        }
                    )

        # 2. Images
        images: list[dict[str, Any]] = []
        seen_img_boxes: list[tuple[int, list[float]]] = []
        for idx, info in enumerate(page.get_image_info(xrefs=True)):
            xref = int(info.get("xref", 0))
            bbox = _rect_to_list(info.get("bbox"), rot_mat)
            seen_img_boxes.append((xref, bbox))
            images.append(
                {
                    "id": f"img_{page_index}_{idx}_{xref}",
                    "index": idx,
                    "xref": xref,
                    "bbox": bbox,
                    "width": int(info.get("width", 0)),
                    "height": int(info.get("height", 0)),
                    "bpc": int(info.get("bpc", 8)),
                    "colorspace": _safe_str(info.get("cs-name", "")),
                    "has_smask": bool(info.get("has-mask") or info.get("smask", 0)),
                    "repeated_on_pages": repeated_imgs.get(str(xref), [page_index]),
                }
            )

        # 3. Vector Drawings / Paths
        drawings: list[dict[str, Any]] = []
        for idx, drw in enumerate(page.get_drawings()):
            d_rect = drw.get("rect")
            bbox = _rect_to_list(d_rect, rot_mat)
            # Keep non-degenerate drawings
            if abs(bbox[2] - bbox[0]) < 0.05 and abs(bbox[3] - bbox[1]) < 0.05:
                continue
            items = drw.get("items", [])
            svg_path = _drawing_items_to_svg_path(items)
            fill_rgb = drw.get("fill")
            stroke_rgb = drw.get("color")
            drawings.append(
                {
                    "id": f"vec_{page_index}_{idx}",
                    "index": idx,
                    "seqno": int(drw.get("seqno", idx)),
                    "bbox": bbox,
                    "type": _safe_str(drw.get("type", "s")),
                    "fill": rgb_tuple_to_hex(fill_rgb) if fill_rgb is not None else None,
                    "color": rgb_tuple_to_hex(stroke_rgb) if stroke_rgb is not None else None,
                    "width": round(float(drw["width"]) if drw.get("width") is not None else 1.0, 2),
                    "fill_opacity": round(float(drw.get("fill_opacity") if drw.get("fill_opacity") is not None else 1.0), 3),
                    "stroke_opacity": round(float(drw.get("stroke_opacity") if drw.get("stroke_opacity") is not None else 1.0), 3),
                    "even_odd": bool(drw.get("even_odd", False)),
                    "close_path": bool(drw.get("closePath", False)),
                    "layer": _safe_str(drw.get("layer")),
                    "item_count": len(items),
                    "svg_path": svg_path[:2000],
                }
            )

        # 4. Annotations
        annotations: list[dict[str, Any]] = []
        for idx, annot in enumerate(page.annots() or []):
            atype = annot.type
            info = annot.info or {}
            colors = annot.colors or {}
            annotations.append(
                {
                    "id": f"ann_{page_index}_{annot.xref}",
                    "index": idx,
                    "xref": int(annot.xref),
                    "type_code": int(atype[0]) if atype else -1,
                    "type_name": _safe_str(atype[1]) if atype and len(atype) > 1 else "Unknown",
                    "bbox": _rect_to_list(annot.rect, rot_mat),
                    "content": _safe_str(info.get("content")),
                    "title": _safe_str(info.get("title")),
                    "subject": _safe_str(info.get("subject")),
                    "opacity": round(float(annot.opacity if annot.opacity >= 0 else 1.0), 3),
                    "stroke_color": rgb_tuple_to_hex(colors.get("stroke")) if colors.get("stroke") else None,
                    "fill_color": rgb_tuple_to_hex(colors.get("fill")) if colors.get("fill") else None,
                }
            )

        # 5. Interactive Form Widgets
        widgets: list[dict[str, Any]] = []
        for idx, wid in enumerate(page.widgets() or []):
            widgets.append(
                {
                    "id": f"wid_{page_index}_{wid.xref}",
                    "index": idx,
                    "xref": int(wid.xref),
                    "field_name": _safe_str(wid.field_name),
                    "field_label": _safe_str(wid.field_label),
                    "field_type": int(wid.field_type),
                    "field_type_string": _safe_str(wid.field_type_string),
                    "field_value": wid.field_value,
                    "bbox": _rect_to_list(wid.rect, rot_mat),
                    "choice_values": list(wid.choice_values or []),
                    "read_only": bool(wid.field_flags & 1),
                    "text_fontsize": round(float(wid.text_fontsize or 12.0), 2),
                }
            )

        page_data: dict[str, Any] = {
            "page_index": page_index,
            "width": round(float(rect.width), 2),
            "height": round(float(rect.height), 2),
            "rotation": int(page.rotation),
            "mediabox": _rect_to_list(page.mediabox),
            "cropbox": _rect_to_list(page.cropbox),
            "text_spans": text_spans,
            "images": images,
            "drawings": drawings,
            "annotations": annotations,
            "widgets": widgets,
            "ocgs": doc_info["ocgs"],
        }

    # 6. Pikepdf page resources & XObjects
    with pikepdf.open(pdf_path) as pdf:
        pike_page = pdf.pages[page_index]
        page_data["xobjects"] = _collect_page_xobjects(pike_page)
        res = pike_page.get("/Resources")
        fonts = []
        extgstates = []
        if res:
            if "/Font" in res:
                for fname, fref in res["/Font"].items():
                    base = _safe_str(fref.get("/BaseFont", "")) if isinstance(fref, pikepdf.Dictionary) else ""
                    fonts.append({"name": str(fname), "base_font": base})
            if "/ExtGState" in res:
                for gname, gref in res["/ExtGState"].items():
                    if isinstance(gref, pikepdf.Dictionary):
                        extgstates.append(
                            {
                                "name": str(gname),
                                "ca": float(gref.get("/ca", 1.0)),
                                "CA": float(gref.get("/CA", 1.0)),
                            }
                        )
        page_data["fonts"] = fonts
        page_data["extgstates"] = extgstates

    _lru_put(_PAGE_CACHE, page_cache_key, page_data, max_items=64)
    return page_data


def get_raw_content_stream(pdf_path: str, page_index: int) -> str:
    """Return decompressed human-readable PDF content stream for a page."""
    with pikepdf.open(pdf_path) as pdf:
        if page_index < 0 or page_index >= len(pdf.pages):
            raise IndexError(f"Page index {page_index} out of range")
        insts = pikepdf.parse_content_stream(pdf.pages[page_index])
        return pikepdf.unparse_content_stream(insts).decode("latin-1", errors="replace")


def render_page_png(pdf_path: str, page_index: int, zoom: float = 1.5) -> bytes:
    """Render a PDF page to PNG bytes at the requested zoom factor (LRU cached)."""
    z_round = round(float(zoom), 2)
    sig = _file_sig(pdf_path)
    rkey = (sig[0], sig[1], sig[2], page_index, z_round)
    cached = _lru_get(_RENDER_CACHE, rkey)
    if cached is not None:
        return cached

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        mat = pymupdf.Matrix(z_round, z_round)
        pix = page.get_pixmap(matrix=mat, alpha=False)
        data = pix.tobytes("png")
    _lru_put(_RENDER_CACHE, rkey, data, max_items=96)
    return data


def extract_image_data_uri(pdf_path: str, xref: int) -> tuple[bytes, str]:
    """Extract an embedded image by xref (compositing any /SMask) and return (bytes, mime_type)."""
    with pymupdf.open(pdf_path) as doc:
        base_img = doc.extract_image(xref)
        if not base_img:
            raise ValueError(f"Image xref {xref} not found")
        smask_xref = int(base_img.get("smask") or 0)
        if smask_xref > 0:
            pix = pymupdf.Pixmap(doc, xref)
            if pix.n - pix.alpha != 3:
                pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            if pix.alpha:
                pix = pymupdf.Pixmap(pix, 0)
            mask_pix = pymupdf.Pixmap(doc, smask_xref)
            rgba_pix = pymupdf.Pixmap(pix, mask_pix)
            return rgba_pix.tobytes("png"), "image/png"
        if int(base_img.get("colorspace") or 3) > 3:
            pix = pymupdf.Pixmap(doc, xref)
            rgb_pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
            return rgb_pix.tobytes("png"), "image/png"
        ext = base_img.get("ext", "png").lower()
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
        return base_img["image"], mime


def image_thumbnail_data_uri(pdf_path: str, xref: int) -> str:
    """Return a data URI preview for an embedded image xref."""
    raw, mime = extract_image_data_uri(pdf_path, xref)
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"
