"""Multi-layer PDF watermark detection and removal engine (structural + raster/OpenCV)."""

from __future__ import annotations

import io
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
import pikepdf
import pymupdf
from PIL import Image

from app.pdf_inspector import inspect_document, inspect_page
from app.pdf_utils import apply_matrix, bbox_iou, is_light_or_faint_hex, mat_mul, matrix_angle_deg

WATERMARK_KEYWORDS_RE = re.compile(
    r"(?:^|[\W_])(watermark|confidential|draft|sample|copy|do\s*not\s*distribute|do\s*not\s*copy|"
    r"internal\s*use|internal\s*only|preview|watermark\s*text|classified|secret|unofficial|"
    r"for\s*review|demo|trial|evaluation|unlicensed|void|duplicate|specimen)(?:$|[\W_])",
    re.IGNORECASE,
)

PATH_CONSTRUCT_OPS = {"m", "l", "c", "v", "y", "h", "re"}
PATH_PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n"}
CLIP_OPS = {"W", "W*"}


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    r = max(0, min(255, int(round(rgb[0] * 255))))
    g = max(0, min(255, int(round(rgb[1] * 255))))
    b = max(0, min(255, int(round(rgb[2] * 255))))
    return f"#{r:02x}{g:02x}{b:02x}"


def _cmyk_to_rgb(c: float, m: float, y: float, k: float) -> tuple[float, float, float]:
    return ((1.0 - c) * (1.0 - k), (1.0 - m) * (1.0 - k), (1.0 - y) * (1.0 - k))


def _decode_pdf_text_op(inst: pikepdf.ContentStreamInstruction) -> str:
    op = str(inst.operator)
    if op in ("Tj", "'") and inst.operands:
        return str(inst.operands[0])
    if op == '"' and len(inst.operands) >= 3:
        return str(inst.operands[2])
    if op == "TJ" and inst.operands and isinstance(inst.operands[0], pikepdf.Array):
        return "".join(str(el) for el in inst.operands[0] if isinstance(el, pikepdf.String))
    return ""


def _resolve_extgstate_alphas(resources: Any) -> dict[str, tuple[float, float]]:
    alphas: dict[str, tuple[float, float]] = {}
    if not resources or "/ExtGState" not in resources:
        return alphas
    for name, gs in resources["/ExtGState"].items():
        if isinstance(gs, pikepdf.Dictionary):
            ca = float(gs.get("/ca", 1.0))
            ca_stroke = float(gs.get("/CA", 1.0))
            alphas[str(name)] = (ca, ca_stroke)
    return alphas


def _resolve_ocg_property_names(resources: Any, target_ocg_xrefs: set[int], target_ocg_names: set[str]) -> set[str]:
    """Find /Properties resource keys (/MC0, etc.) that map to any targeted OCG."""
    matched: set[str] = set()
    if not resources or "/Properties" not in resources:
        return matched
    for prop_name, prop_obj in resources["/Properties"].items():
        if not isinstance(prop_obj, pikepdf.Dictionary):
            continue
        ptype = str(prop_obj.get("/Type", ""))
        if ptype == "/OCG":
            xref = prop_obj.objgen[0] if hasattr(prop_obj, "objgen") else -1
            oname = str(prop_obj.get("/Name", "")).strip()
            if xref in target_ocg_xrefs or (oname and oname.lower() in target_ocg_names):
                matched.add(str(prop_name))
        elif ptype == "/OCMD":
            ocgs = prop_obj.get("/OCGs")
            ocg_list = ocgs if isinstance(ocgs, pikepdf.Array) else ([ocgs] if ocgs else [])
            for o in ocg_list:
                if isinstance(o, pikepdf.Dictionary):
                    xref = o.objgen[0] if hasattr(o, "objgen") else -1
                    oname = str(o.get("/Name", "")).strip()
                    if xref in target_ocg_xrefs or (oname and oname.lower() in target_ocg_names):
                        matched.add(str(prop_name))
                        break
    return matched


def detect_watermarks(pdf_path: str) -> dict[str, Any]:
    """Scan all pages of a PDF and return categorized watermark candidates."""
    doc_info = inspect_document(pdf_path)
    page_count = doc_info["page_count"]
    candidates: list[dict[str, Any]] = []

    # 1. OCG Layer Candidates
    for ocg in doc_info.get("ocgs", []):
        name = ocg["name"]
        score = 0.0
        reasons: list[str] = []
        if WATERMARK_KEYWORDS_RE.search(name):
            score += 0.9
            reasons.append(f"Layer name matches watermark keyword ('{name}')")
        elif "layer" not in name.lower():
            score += 0.35
            reasons.append("Optional Content Group (layer) can carry overlays")
        candidates.append(
            {
                "id": f"wm_ocg_{ocg['xref']}",
                "category": "ocg",
                "title": f"Layer: {name}",
                "detail": "; ".join(reasons) or "Optional Content Group",
                "confidence": round(min(1.0, score), 2),
                "recommended": score >= 0.7,
                "pages": list(range(page_count)),
                "payload": {"ocg_xref": ocg["xref"], "ocg_name": name},
            }
        )

    # 2. Form XObject Candidates
    for xo in doc_info.get("xobjects", []):
        if xo["subtype"] != "/Form":
            continue
        txt = xo.get("text_preview", "")
        pages = xo.get("pages", [])
        score = 0.0
        reasons = []
        if WATERMARK_KEYWORDS_RE.search(txt):
            score += 0.75
            reasons.append(f"Contains watermark text '{txt[:40]}'")
        if page_count > 1 and len(pages) >= max(2, math.ceil(page_count * 0.5)):
            score += 0.35
            reasons.append(f"Repeated on {len(pages)}/{page_count} pages")
        if not reasons:
            reasons.append("Form XObject overlay")
        candidates.append(
            {
                "id": f"wm_xobj_{xo['objgen'].replace(':', '_')}",
                "category": "xobject",
                "title": f"Form XObject {'/'.join(xo['names'])} ({txt[:32] or xo['objgen']})",
                "detail": "; ".join(reasons),
                "confidence": round(min(1.0, score), 2),
                "recommended": score >= 0.65,
                "pages": pages,
                "payload": {"objgen": xo["objgen"], "names": xo["names"], "text_preview": txt},
            }
        )

    # 3. Repeated Image Candidates (collect placement metadata across pages first)
    image_meta: dict[int, dict[str, Any]] = {}
    with pymupdf.open(pdf_path) as doc:
        for pidx, page in enumerate(doc):
            p_area = max(1.0, float(page.rect.width * page.rect.height))
            ph = max(1.0, float(page.rect.height))
            for im in page.get_image_info(xrefs=True):
                xref = int(im.get("xref", 0))
                if xref <= 0:
                    continue
                b = im["bbox"]
                area_ratio = max(0.0, (b[2] - b[0]) * (b[3] - b[1])) / p_area
                cy_ratio = ((b[1] + b[3]) * 0.5) / ph
                rec = image_meta.setdefault(xref, {"has_smask": False, "max_area": 0.0, "in_header": True})
                if im.get("has-mask") or im.get("smask", 0):
                    rec["has_smask"] = True
                rec["max_area"] = max(rec["max_area"], area_ratio)
                if cy_ratio > 0.16:
                    rec["in_header"] = False

    for xref_str, pidxs in doc_info.get("repeated_image_xrefs", {}).items():
        xref = int(xref_str)
        meta = image_meta.get(xref, {"has_smask": False, "max_area": 0.0, "in_header": False})
        score = 0.45
        reasons = [f"Identical image appears on {len(pidxs)} pages: {[p + 1 for p in pidxs[:6]]}"]
        if meta["has_smask"]:
            score += 0.35
            reasons.append("Has transparency mask (overlay)")
        if meta["max_area"] >= 0.06:
            score += 0.2
            reasons.append("Covers significant page area")
        if meta["in_header"] and not meta["has_smask"] and meta["max_area"] < 0.05:
            score = min(score, 0.45)
            reasons.append("Located in top header margin (likely letterhead logo)")
        candidates.append(
            {
                "id": f"wm_img_{xref}",
                "category": "image",
                "title": f"Repeated Image (xref {xref})",
                "detail": "; ".join(reasons),
                "confidence": round(min(1.0, score), 2),
                "recommended": score >= 0.70 and len(pidxs) >= 2 and page_count >= 2,
                "pages": pidxs,
                "payload": {"image_xref": xref},
            }
        )

    # 4. Per-page Annotations, Diagonal/Faint/Repeated Text, and Scanned Page detection
    repeated_text_counter: dict[tuple[str, int, int], list[tuple[int, dict[str, Any]]]] = {}
    scanned_pages: list[int] = []

    with pymupdf.open(pdf_path) as doc:
        for pidx, page in enumerate(doc):
            p_area = max(1.0, float(page.rect.width * page.rect.height))
            pdata = inspect_page(pdf_path, pidx)

            # Annotations
            for ann in pdata["annotations"]:
                tname = ann["type_name"]
                content = ann["content"] or ann["subject"] or ann["title"]
                score = 0.0
                reasons = []
                if tname in ("Watermark", "Stamp"):
                    score += 0.9
                    reasons.append(f"Annotation subtype is {tname}")
                if content and WATERMARK_KEYWORDS_RE.search(content):
                    score += 0.65
                    reasons.append(f"Annotation text matches '{content[:40]}'")
                if ann["opacity"] < 0.85:
                    score += 0.25
                    reasons.append(f"Semi-transparent ({int(ann['opacity']*100)}%)")
                if score > 0:
                    candidates.append(
                        {
                            "id": f"wm_ann_{pidx}_{ann['xref']}",
                            "category": "annotation",
                            "title": f"Annotation ({tname}): {content[:30] or 'Untitled'} (p.{pidx + 1})",
                            "detail": "; ".join(reasons),
                            "confidence": round(min(1.0, score), 2),
                            "recommended": score >= 0.6,
                            "pages": [pidx],
                            "payload": {"xref": ann["xref"], "page_index": pidx, "type_name": tname, "bbox": ann["bbox"]},
                        }
                    )

            # Text spans
            for sp in pdata["text_spans"]:
                txt = sp["text"].strip()
                angle = abs(sp["angle"])
                is_diag = (3.0 < angle < 87.0) or (93.0 < angle < 177.0)
                is_faint = is_light_or_faint_hex(sp["color"], 0.60)
                is_huge = sp["size"] >= 28.0
                is_short_banner = len(txt) <= 48
                is_kw = bool(WATERMARK_KEYWORDS_RE.search(txt)) and (is_short_banner or is_diag or is_faint or is_huge)

                score = 0.0
                reasons = []
                if is_diag:
                    score += 0.55
                    reasons.append(f"Rotated diagonal text ({sp['angle']} deg)")
                if is_faint:
                    score += 0.35
                    reasons.append(f"Faint/light color ({sp['color']})")
                if is_huge:
                    score += 0.2
                    reasons.append(f"Large overlay size ({sp['size']}pt)")
                if is_kw:
                    score += 0.45
                    reasons.append("Matches watermark keyword")

                if score >= 0.55:
                    candidates.append(
                        {
                            "id": f"wm_txt_{sp['sig']}_{pidx}",
                            "category": "text",
                            "title": f"Text: \"{txt[:40]}\" (p.{pidx + 1})",
                            "detail": "; ".join(reasons),
                            "confidence": round(min(1.0, score), 2),
                            "recommended": score >= 0.7,
                            "pages": [pidx],
                            "payload": {
                                "text": txt,
                                "angle": sp["angle"],
                                "color": sp["color"],
                                "size": sp["size"],
                                "bbox": sp["bbox"],
                                "page_index": pidx,
                            },
                        }
                    )

                # Track repeated spans across pages at matching position
                if page_count >= 2 and 2 <= len(txt) <= 48:
                    key = (txt, int(round(sp["bbox"][0] / 8.0)), int(round(sp["bbox"][1] / 8.0)))
                    repeated_text_counter.setdefault(key, []).append((pidx, sp))

            # Check for raster/scanned page (large background image, minimal vector text)
            if len(pdata["text_spans"]) <= 2 and pdata["images"]:
                max_img_area = max(
                    max(0.0, (im["bbox"][2] - im["bbox"][0]) * (im["bbox"][3] - im["bbox"][1]))
                    for im in pdata["images"]
                )
                if max_img_area >= p_area * 0.65:
                    scanned_pages.append(pidx)

    # Repeated cross-page text candidates (short banners/headers/watermarks, not dark body prose)
    for (txt, _, _), occs in repeated_text_counter.items():
        pidxs = sorted(set(p for p, _ in occs))
        if len(pidxs) >= max(2, math.ceil(page_count * 0.5)):
            sample_sp = occs[0][1]
            is_faint = is_light_or_faint_hex(sample_sp["color"], 0.6)
            is_diag = abs(sample_sp["angle"]) > 2
            is_kw = bool(WATERMARK_KEYWORDS_RE.search(txt)) and (len(txt) <= 45 or is_faint or is_diag or sample_sp["size"] >= 18)
            if is_kw or is_faint or is_diag:
                candidates.append(
                    {
                        "id": f"wm_reptxt_{abs(hash(txt)) % 1000000}",
                        "category": "repeated_text",
                        "title": f"Repeated Text Across {len(pidxs)} Pages: \"{txt[:38]}\"",
                        "detail": f"Identical text at same coordinates on pages {[p + 1 for p in pidxs[:6]]}",
                        "confidence": 0.85,
                        "recommended": True,
                        "pages": pidxs,
                        "payload": {"text": txt, "bbox": sample_sp["bbox"]},
                    }
                )

    if scanned_pages:
        candidates.append(
            {
                "id": "wm_scanned_raster",
                "category": "scanned_raster",
                "title": f"Scanned / Raster Pages ({len(scanned_pages)} page{'s' if len(scanned_pages) != 1 else ''})",
                "detail": "Page content is rasterized image; use Tint/Color Watermark Cleaner or Brush Inpaint if a watermark is baked in.",
                "confidence": 0.6,
                "recommended": False,
                "pages": scanned_pages,
                "payload": {"pages": scanned_pages},
            }
        )

    # Deduplicate overlapping text candidates that match exact same text on same page
    candidates.sort(key=lambda c: (-float(c["confidence"]), c["category"]))
    return {
        "page_count": page_count,
        "candidates": candidates,
        "scanned_pages": scanned_pages,
    }


@dataclass
class StreamFilterRules:
    remove_xobject_names: set[str] = field(default_factory=set)
    remove_xobject_objgens: set[str] = field(default_factory=set)
    remove_oc_props: set[str] = field(default_factory=set)
    remove_text_exact: set[str] = field(default_factory=set)
    remove_text_regex: re.Pattern | None = None
    remove_diagonal_text: bool = False
    max_text_opacity: float | None = None  # e.g., 0.85 removes text drawn with ca < 0.85
    min_text_luminance: float | None = None  # e.g., 0.62 removes light gray/pastel text
    min_text_size: float | None = None
    remove_vector_max_opacity: float | None = None
    remove_vector_min_luminance: float | None = None
    remove_region_pdf_rects: list[tuple[float, float, float, float]] = field(default_factory=list)
    remove_region_text: bool = True
    remove_image_rects_pdf: list[tuple[float, float, float, float]] = field(default_factory=list)
    remove_all_faint_or_diag: bool = False


def _matches_text_rule(
    text: str,
    rules: StreamFilterRules,
    tm: tuple[float, float, float, float, float, float],
    ctm: tuple[float, float, float, float, float, float],
    ca: float,
    fill_rgb: tuple[float, float, float],
    font_size: float,
) -> bool:
    stripped = text.strip()
    if not stripped:
        return False

    combined = mat_mul(tm, ctm)
    angle = abs(matrix_angle_deg(combined[0], combined[1]))
    is_diag = (3.0 < angle < 87.0) or (93.0 < angle < 177.0)
    eff_size = font_size * math.hypot(combined[0], combined[1])
    hex_col = _rgb_to_hex(fill_rgb)
    is_faint_col = is_light_or_faint_hex(hex_col, rules.min_text_luminance or 0.62)

    if rules.remove_text_exact and stripped in rules.remove_text_exact:
        return True
    if rules.remove_text_regex and rules.remove_text_regex.search(stripped):
        return True
    if rules.remove_diagonal_text and is_diag:
        return True
    if rules.max_text_opacity is not None and ca <= rules.max_text_opacity:
        return True
    if rules.min_text_luminance is not None and is_faint_col:
        return True
    if rules.min_text_size is not None and eff_size >= rules.min_text_size:
        return True
    is_kw_banner = bool(WATERMARK_KEYWORDS_RE.search(stripped)) and len(stripped) <= 44 and (
        is_diag or ca < 0.9 or is_faint_col or eff_size >= 18.0 or stripped.isupper()
    )
    if rules.remove_all_faint_or_diag and (
        is_diag or ca < 0.82 or (is_light_or_faint_hex(hex_col, 0.65) and eff_size >= 18) or is_kw_banner
    ):
        return True
    if rules.remove_region_text and rules.remove_region_pdf_rects:
        tx, ty = combined[4], combined[5]
        for rx0, ry0, rx1, ry1 in rules.remove_region_pdf_rects:
            if rx0 <= tx <= rx1 and ry0 <= ty <= ry1:
                return True
    return False


def _filter_content_instructions(
    insts: list[Any],
    resources: Any,
    rules: StreamFilterRules,
    visited_xobjs: set[str],
    pdf: pikepdf.Pdf,
    clone_shared_xobjs: bool = False,
) -> tuple[list[Any], int]:
    """Filter a parsed PDF content stream, tracking graphics state and recursion into Form XObjects."""
    extg_alphas = _resolve_extgstate_alphas(resources)
    xobj_dict = resources.get("/XObject") if resources and "/XObject" in resources else {}

    state_stack: list[dict[str, Any]] = []
    state: dict[str, Any] = {
        "ctm": (1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
        "ca": 1.0,
        "CA": 1.0,
        "fill_rgb": (0.0, 0.0, 0.0),
        "stroke_rgb": (0.0, 0.0, 0.0),
        "font_name": "",
        "font_size": 12.0,
    }

    in_text = False
    tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    leading = 0.0

    oc_skip_depth = 0
    oc_stack: list[bool] = []  # True if this marked-content block is skipped

    path_buffer: list[Any] = []
    path_pts: list[tuple[float, float]] = []

    out: list[Any] = []
    removed_count = 0

    for inst in insts:
        op = str(inst.operator)
        ops = inst.operands

        # Marked Content tracking (OCG removal)
        if op in ("BDC", "BMC"):
            skip_here = False
            if op == "BDC" and len(ops) >= 2 and str(ops[0]) == "/OC":
                prop_name = str(ops[1])
                if prop_name in rules.remove_oc_props:
                    skip_here = True
            oc_stack.append(skip_here)
            if skip_here:
                oc_skip_depth += 1
                removed_count += 1
                continue
            if oc_skip_depth > 0:
                removed_count += 1
                continue
            out.append(inst)
            continue

        if op == "EMC":
            was_skip = oc_stack.pop() if oc_stack else False
            if oc_skip_depth > 0:
                if was_skip:
                    oc_skip_depth -= 1
                removed_count += 1
                continue
            out.append(inst)
            continue

        if oc_skip_depth > 0:
            removed_count += 1
            continue

        # Graphics state updates
        if op == "q":
            state_stack.append(dict(state))
            out.append(inst)
            continue
        if op == "Q":
            if state_stack:
                state = state_stack.pop()
            out.append(inst)
            continue
        if op == "cm" and len(ops) >= 6:
            m = tuple(float(x) for x in ops[:6])
            state["ctm"] = mat_mul(m, state["ctm"])
        elif op == "gs" and ops:
            gname = str(ops[0])
            if gname in extg_alphas:
                state["ca"], state["CA"] = extg_alphas[gname]
        elif op == "g" and ops:
            v = float(ops[0])
            state["fill_rgb"] = (v, v, v)
        elif op == "G" and ops:
            v = float(ops[0])
            state["stroke_rgb"] = (v, v, v)
        elif op == "rg" and len(ops) >= 3:
            state["fill_rgb"] = (float(ops[0]), float(ops[1]), float(ops[2]))
        elif op == "RG" and len(ops) >= 3:
            state["stroke_rgb"] = (float(ops[0]), float(ops[1]), float(ops[2]))
        elif op == "k" and len(ops) >= 4:
            state["fill_rgb"] = _cmyk_to_rgb(*(float(x) for x in ops[:4]))
        elif op == "K" and len(ops) >= 4:
            state["stroke_rgb"] = _cmyk_to_rgb(*(float(x) for x in ops[:4]))
        elif op == "Tf" and len(ops) >= 2:
            state["font_name"] = str(ops[0])
            state["font_size"] = float(ops[1])
        elif op == "TL" and ops:
            leading = float(ops[0])

        # Text object tracking
        if op == "BT":
            in_text = True
            tm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            tlm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            out.append(inst)
            continue
        if op == "ET":
            in_text = False
            out.append(inst)
            continue

        if in_text:
            if op == "Tm" and len(ops) >= 6:
                tm = tuple(float(x) for x in ops[:6])
                tlm = tm
            elif op == "Td" and len(ops) >= 2:
                tlm = mat_mul((1.0, 0.0, 0.0, 1.0, float(ops[0]), float(ops[1])), tlm)
                tm = tlm
            elif op == "TD" and len(ops) >= 2:
                leading = -float(ops[1])
                tlm = mat_mul((1.0, 0.0, 0.0, 1.0, float(ops[0]), float(ops[1])), tlm)
                tm = tlm
            elif op == "T*":
                tlm = mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -leading), tlm)
                tm = tlm

            if op in ("Tj", "TJ", "'", '"'):
                if op == "'":
                    tlm = mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -leading), tlm)
                    tm = tlm
                elif op == '"' and len(ops) >= 2:
                    tlm = mat_mul((1.0, 0.0, 0.0, 1.0, 0.0, -leading), tlm)
                    tm = tlm
                txt = _decode_pdf_text_op(inst)
                if _matches_text_rule(
                    txt,
                    rules,
                    tm,
                    state["ctm"],
                    state["ca"],
                    state["fill_rgb"],
                    state["font_size"],
                ):
                    removed_count += 1
                    # Preserve line spacing if ' or " was used so subsequent text doesn't shift.
                    if op in ("'", '"'):
                        out.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("T*")))
                    continue
                out.append(inst)
                continue

        # Path buffering for selective vector watermark removal
        if op in PATH_CONSTRUCT_OPS and not in_text:
            path_buffer.append(inst)
            if op in ("m", "l") and len(ops) >= 2:
                path_pts.append(apply_matrix(state["ctm"], float(ops[0]), float(ops[1])))
            elif op == "re" and len(ops) >= 4:
                x, y, w, h = float(ops[0]), float(ops[1]), float(ops[2]), float(ops[3])
                path_pts.append(apply_matrix(state["ctm"], x, y))
                path_pts.append(apply_matrix(state["ctm"], x + w, y + h))
            elif op == "c" and len(ops) >= 6:
                path_pts.append(apply_matrix(state["ctm"], float(ops[0]), float(ops[1])))
                path_pts.append(apply_matrix(state["ctm"], float(ops[2]), float(ops[3])))
                path_pts.append(apply_matrix(state["ctm"], float(ops[4]), float(ops[5])))
            elif op in ("v", "y") and len(ops) >= 4:
                path_pts.append(apply_matrix(state["ctm"], float(ops[0]), float(ops[1])))
                path_pts.append(apply_matrix(state["ctm"], float(ops[2]), float(ops[3])))
            continue

        if op in PATH_PAINT_OPS and path_buffer:
            path_buffer.append(inst)
            drop_path = False
            if rules.remove_vector_max_opacity is not None:
                eff_alpha = min(state["ca"], state["CA"])
                if eff_alpha <= rules.remove_vector_max_opacity:
                    drop_path = True
            if not drop_path and rules.remove_vector_min_luminance is not None:
                fhex = _rgb_to_hex(state["fill_rgb"])
                shex = _rgb_to_hex(state["stroke_rgb"])
                if is_light_or_faint_hex(fhex, rules.remove_vector_min_luminance) and is_light_or_faint_hex(
                    shex, rules.remove_vector_min_luminance
                ):
                    drop_path = True
            if not drop_path and rules.remove_region_pdf_rects and path_pts:
                px0 = min(p[0] for p in path_pts)
                py0 = min(p[1] for p in path_pts)
                px1 = max(p[0] for p in path_pts)
                py1 = max(p[1] for p in path_pts)
                for rx0, ry0, rx1, ry1 in rules.remove_region_pdf_rects:
                    if bbox_iou((px0, py0, px1, py1), (rx0, ry0, rx1, ry1)) > 0.35:
                        drop_path = True
                        break
            if drop_path:
                removed_count += 1
            else:
                out.extend(path_buffer)
            path_buffer = []
            path_pts = []
            continue

        # If a clip op appears after path construction, flush path buffer so clipping stays intact
        if op in CLIP_OPS and path_buffer:
            out.extend(path_buffer)
            out.append(inst)
            path_buffer = []
            path_pts = []
            continue
        if path_buffer:
            out.extend(path_buffer)
            path_buffer = []
            path_pts = []

        # XObject invocation (/Do)
        if op == "Do" and ops:
            xname = str(ops[0])
            xobj = xobj_dict.get(xname) if hasattr(xobj_dict, "get") else None
            objgen = f"{xobj.objgen[0]}:{xobj.objgen[1]}" if xobj is not None and hasattr(xobj, "objgen") else ""
            if xname in rules.remove_xobject_names or (objgen and objgen in rules.remove_xobject_objgens):
                removed_count += 1
                continue

            # Check image placement match
            if xobj is not None and str(xobj.get("/Subtype", "")) == "/Image":
                if rules.remove_image_rects_pdf:
                    corners = [
                        apply_matrix(state["ctm"], 0.0, 0.0),
                        apply_matrix(state["ctm"], 1.0, 0.0),
                        apply_matrix(state["ctm"], 0.0, 1.0),
                        apply_matrix(state["ctm"], 1.0, 1.0),
                    ]
                    ix0 = min(c[0] for c in corners)
                    iy0 = min(c[1] for c in corners)
                    ix1 = max(c[0] for c in corners)
                    iy1 = max(c[1] for c in corners)
                    matched_img = any(
                        bbox_iou((ix0, iy0, ix1, iy1), r) > 0.45 for r in rules.remove_image_rects_pdf
                    )
                    if matched_img:
                        removed_count += 1
                        continue

            # Recurse into Form XObjects if needed
            if xobj is not None and str(xobj.get("/Subtype", "")) == "/Form" and objgen not in visited_xobjs:
                visited_xobjs.add(objgen)
                try:
                    sub_insts = pikepdf.parse_content_stream(xobj)
                    sub_res = xobj.get("/Resources") or resources
                    sub_filtered, sub_removed = _filter_content_instructions(
                        sub_insts, sub_res, rules, visited_xobjs, pdf, clone_shared_xobjs=clone_shared_xobjs
                    )
                    if sub_removed > 0:
                        new_bytes = pikepdf.unparse_content_stream(sub_filtered)
                        if clone_shared_xobjs and hasattr(xobj_dict, "__setitem__"):
                            cloned = pdf.make_stream(new_bytes)
                            for k, v in xobj.items():
                                if str(k) not in ("/Length", "/Filter", "/DecodeParms"):
                                    cloned[k] = v
                            xobj_dict[xname] = pdf.make_indirect(cloned)
                        else:
                            xobj.write(new_bytes)
                        removed_count += sub_removed
                except Exception:
                    pass

        out.append(inst)

    if path_buffer:
        out.extend(path_buffer)

    return out, removed_count


def _page_rect_to_pdf_rect(page: pymupdf.Page, bbox_xy: list[float]) -> tuple[float, float, float, float]:
    """Convert PyMuPDF top-left page coordinates [x0, y0, x1, y1] to PDF bottom-left user space."""
    inv = ~page.transformation_matrix
    r = pymupdf.Rect(bbox_xy) * inv
    r.normalize()
    return (float(r.x0), float(r.y0), float(r.x1), float(r.y1))


def _remove_raster_watermarks_from_page(
    pdf_path: str,
    out_path: str,
    page_indices: list[int],
    mode: str = "tint",
    tint_strength: float = 0.55,
    gray_min: int = 135,
    gray_max: int = 248,
    inpaint_boxes_norm: list[list[float]] | None = None,
    inpaint_strokes_norm: list[list[list[float]]] | None = None,
    brush_radius_norm: float = 0.025,
    dpi: int = 220,
) -> int:
    """Clean baked-in watermarks on raster/scanned PDF pages using OpenCV."""
    doc = pymupdf.open(pdf_path)
    cleaned_pages = 0
    try:
        for pidx in page_indices:
            if pidx < 0 or pidx >= len(doc):
                continue
            page = doc[pidx]
            rect = page.rect
            scale = dpi / 72.0
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            h, w = bgr.shape[:2]

            # Estimate bright paper color (90th percentile per channel)
            paper_bgr = np.percentile(bgr.reshape(-1, 3), 92, axis=0).astype(np.uint8)
            paper_bgr = np.maximum(paper_bgr, np.array([242, 242, 242], dtype=np.uint8))

            if mode in ("tint", "auto_tint"):
                hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
                gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
                sat = hsv[:, :, 1]
                val = hsv[:, :, 2]

                # Colored semi-transparent stamps / watermarks (non-black ink with noticeable saturation)
                sat_thresh = max(18, int(80 - tint_strength * 55))
                colored_wm = (sat >= sat_thresh) & (val >= 75)

                # Faint gray watermarks brighter than dark printed text (e.g. light gray DRAFT)
                luma_low = max(90, int(gray_min - tint_strength * 25))
                faint_gray_wm = (gray >= luma_low) & (gray <= gray_max) & (sat < sat_thresh)

                mask = (colored_wm | faint_gray_wm).astype(np.uint8) * 255
                # Preserve very thin crisp dark edges by slightly eroding if needed, or clean noise
                kernel = np.ones((2, 2), np.uint8)
                mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

                # Replace masked watermark pixels with clean paper background, then smooth edges
                cleaned = bgr.copy()
                cleaned[mask > 0] = paper_bgr
                bgr = cleaned

            elif mode == "inpaint":
                mask = np.zeros((h, w), dtype=np.uint8)
                for box in inpaint_boxes_norm or []:
                    if len(box) == 4:
                        x0 = max(0, min(w - 1, int(box[0] * w)))
                        y0 = max(0, min(h - 1, int(box[1] * h)))
                        x1 = max(0, min(w, int(box[2] * w)))
                        y1 = max(0, min(h, int(box[3] * h)))
                        cv2.rectangle(mask, (x0, y0), (x1, y1), 255, -1)
                radius_px = max(3, int(brush_radius_norm * min(w, h)))
                for stroke in inpaint_strokes_norm or []:
                    pts = [(int(pt[0] * w), int(pt[1] * h)) for pt in stroke if len(pt) >= 2]
                    for i in range(len(pts)):
                        if i == 0:
                            cv2.circle(mask, pts[0], radius_px, 255, -1)
                        else:
                            cv2.line(mask, pts[i - 1], pts[i], 255, thickness=radius_px * 2)
                if np.any(mask > 0):
                    mask = cv2.dilate(mask, np.ones((5, 5), np.uint8), iterations=1)
                    bgr = cv2.inpaint(bgr, mask, inpaintRadius=5, flags=cv2.INPAINT_TELEA)

            rgb_out = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            pil_out = Image.fromarray(rgb_out)
            buf = io.BytesIO()
            pil_out.save(buf, format="PNG", optimize=True)

            # Replace page contents cleanly with the de-watermarked image at original page rect
            new_page = doc.new_page(pno=pidx, width=rect.width, height=rect.height)
            new_page.insert_image(pymupdf.Rect(0, 0, rect.width, rect.height), stream=buf.getvalue())
            doc.delete_page(pidx + 1)
            cleaned_pages += 1

        doc.save(out_path, deflate=True, garbage=3)
    finally:
        doc.close()
    return cleaned_pages


def remove_watermarks(pdf_path: str, out_path: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Execute structural and/or raster watermark removal according to `plan`.

    `plan` may include:
      - `pages`: list[int] | None (None or empty = all pages)
      - `annot_xrefs`: list[int]
      - `ocg_xrefs`: list[int]
      - `ocg_names`: list[str]
      - `xobject_objgens`: list[str]
      - `xobject_names`: list[str]
      - `image_xrefs`: list[int]
      - `text_exact`: list[str]
      - `text_regex`: str | None
      - `remove_diagonal_text`: bool
      - `max_text_opacity`: float | None
      - `min_text_luminance`: float | None
      - `min_text_size`: float | None
      - `remove_vector_max_opacity`: float | None
      - `remove_vector_min_luminance`: float | None
      - `remove_all_faint_or_diag`: bool
      - `region_boxes_pdf`: list[[x0,y0,x1,y1]] (top-left page coords, converted per page)
      - `raster_cleanup`: dict | None  (mode='tint'|'inpaint', ...)
    """
    summary = {"removed_ops": 0, "removed_annots": 0, "removed_ocgs": 0, "cleaned_raster_pages": 0}

    # Build per-page image rects and user-space conversion via PyMuPDF first
    target_pages: set[int] | None = set(plan["pages"]) if plan.get("pages") else None
    image_xref_targets = {int(x) for x in plan.get("image_xrefs", [])}

    page_image_rects_pdf: dict[int, list[tuple[float, float, float, float]]] = {}
    page_region_rects_pdf: dict[int, list[tuple[float, float, float, float]]] = {}
    region_boxes_tl = plan.get("region_boxes_tl", [])

    with pymupdf.open(pdf_path) as doc:
        all_page_indices = list(range(len(doc)))
        active_pages = sorted(target_pages) if target_pages is not None else all_page_indices

        for pidx in active_pages:
            if pidx < 0 or pidx >= len(doc):
                continue
            page = doc[pidx]
            if image_xref_targets:
                for info in page.get_image_info(xrefs=True):
                    if int(info.get("xref", 0)) in image_xref_targets:
                        page_image_rects_pdf.setdefault(pidx, []).append(
                            _page_rect_to_pdf_rect(page, list(info["bbox"]))
                        )
            for box in region_boxes_tl:
                page_region_rects_pdf.setdefault(pidx, []).append(_page_rect_to_pdf_rect(page, box))

    annot_xref_targets = {int(x) for x in plan.get("annot_xrefs", [])}
    ocg_xref_targets = {int(x) for x in plan.get("ocg_xrefs", [])}
    ocg_name_targets = {str(n).strip().lower() for n in plan.get("ocg_names", []) if str(n).strip()}
    xobj_objgen_targets = {str(o) for o in plan.get("xobject_objgens", [])}
    xobj_name_targets = {str(n) if str(n).startswith("/") else f"/{n}" for n in plan.get("xobject_names", [])}
    text_exact_targets = {str(t).strip() for t in plan.get("text_exact", []) if str(t).strip()}
    try:
        text_regex = re.compile(plan["text_regex"], re.IGNORECASE) if plan.get("text_regex") else None
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc

    # Include image XObject objgens directly when matching image_xref_targets
    for xref in image_xref_targets:
        xobj_objgen_targets.add(f"{xref}:0")

    with pikepdf.open(pdf_path) as pdf:
        for pidx, page in enumerate(pdf.pages):
            if target_pages is not None and pidx not in target_pages:
                continue

            # 1. Remove matching Annotations
            if "/Annots" in page and (annot_xref_targets or plan.get("remove_watermark_annots")):
                kept_annots = []
                for ann in page["/Annots"]:
                    try:
                        ann_obj = ann.get_object() if hasattr(ann, "get_object") else ann
                        axref = ann_obj.objgen[0] if hasattr(ann_obj, "objgen") else -1
                        subtype = str(ann_obj.get("/Subtype", ""))
                        content = str(ann_obj.get("/Contents", ""))
                        is_target = axref in annot_xref_targets
                        if plan.get("remove_watermark_annots") and (
                            subtype in ("/Watermark", "/Stamp") or WATERMARK_KEYWORDS_RE.search(content)
                        ):
                            is_target = True
                        if is_target:
                            summary["removed_annots"] += 1
                            continue
                    except Exception:
                        pass
                    kept_annots.append(ann)
                if kept_annots:
                    page["/Annots"] = pikepdf.Array(kept_annots)
                else:
                    del page["/Annots"]

            # 2. Content stream filtering (OCGs, XObjects, Text, Vector paths, Images)
            res = page.get("/Resources")
            oc_props = _resolve_ocg_property_names(res, ocg_xref_targets, ocg_name_targets)
            rules = StreamFilterRules(
                remove_xobject_names=xobj_name_targets,
                remove_xobject_objgens=xobj_objgen_targets,
                remove_oc_props=oc_props,
                remove_text_exact=text_exact_targets,
                remove_text_regex=text_regex,
                remove_diagonal_text=bool(plan.get("remove_diagonal_text", False)),
                max_text_opacity=plan.get("max_text_opacity"),
                min_text_luminance=plan.get("min_text_luminance"),
                min_text_size=plan.get("min_text_size"),
                remove_vector_max_opacity=plan.get("remove_vector_max_opacity"),
                remove_vector_min_luminance=plan.get("remove_vector_min_luminance"),
                remove_region_pdf_rects=page_region_rects_pdf.get(pidx, []),
                remove_image_rects_pdf=page_image_rects_pdf.get(pidx, []),
                remove_all_faint_or_diag=bool(plan.get("remove_all_faint_or_diag", False)),
            )

            need_stream_pass = any(
                [
                    rules.remove_xobject_names,
                    rules.remove_xobject_objgens,
                    rules.remove_oc_props,
                    rules.remove_text_exact,
                    rules.remove_text_regex is not None,
                    rules.remove_diagonal_text,
                    rules.max_text_opacity is not None,
                    rules.min_text_luminance is not None,
                    rules.min_text_size is not None,
                    rules.remove_vector_max_opacity is not None,
                    rules.remove_vector_min_luminance is not None,
                    rules.remove_region_pdf_rects,
                    rules.remove_image_rects_pdf,
                    rules.remove_all_faint_or_diag,
                ]
            )
            if need_stream_pass:
                insts = pikepdf.parse_content_stream(page)
                filtered, removed_ops = _filter_content_instructions(
                    insts, res, rules, set(), pdf, clone_shared_xobjs=(target_pages is not None)
                )
                if removed_ops > 0:
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(filtered))
                    summary["removed_ops"] += removed_ops

                # Clean unused XObject dict keys so removed Form/Image XObjects don't linger
                if res and "/XObject" in res:
                    xdict = res["/XObject"]
                    for k in list(xdict.keys()):
                        v = xdict[k]
                        og = f"{v.objgen[0]}:{v.objgen[1]}" if hasattr(v, "objgen") else ""
                        if str(k) in xobj_name_targets or og in xobj_objgen_targets:
                            del xdict[k]

        # 3. Remove targeted OCGs from Root /OCProperties
        if (ocg_xref_targets or ocg_name_targets) and "/OCProperties" in pdf.Root:
            ocprops = pdf.Root["/OCProperties"]
            if "/OCGs" in ocprops:
                kept_ocgs = []
                for o in ocprops["/OCGs"]:
                    xref = o.objgen[0] if hasattr(o, "objgen") else -1
                    oname = str(o.get("/Name", "")).strip().lower() if isinstance(o, pikepdf.Dictionary) else ""
                    if xref in ocg_xref_targets or (oname and oname in ocg_name_targets):
                        summary["removed_ocgs"] += 1
                    else:
                        kept_ocgs.append(o)
                if kept_ocgs:
                    ocprops["/OCGs"] = pikepdf.Array(kept_ocgs)
                else:
                    del pdf.Root["/OCProperties"]

        pdf.remove_unreferenced_resources()
        pdf.save(out_path)

    # 4. Optional OpenCV Raster Cleanup pass (if requested for scanned PDFs)
    raster_cfg = plan.get("raster_cleanup")
    if raster_cfg and raster_cfg.get("enabled"):
        r_pages = raster_cfg.get("pages")
        if not r_pages:
            r_pages = active_pages
        cleaned = _remove_raster_watermarks_from_page(
            out_path,
            out_path + ".tmp.pdf",
            page_indices=r_pages,
            mode=raster_cfg.get("mode", "tint"),
            tint_strength=float(raster_cfg.get("tint_strength", 0.55)),
            gray_min=int(raster_cfg.get("gray_min", 135)),
            gray_max=int(raster_cfg.get("gray_max", 248)),
            inpaint_boxes_norm=raster_cfg.get("inpaint_boxes_norm"),
            inpaint_strokes_norm=raster_cfg.get("inpaint_strokes_norm"),
            brush_radius_norm=float(raster_cfg.get("brush_radius_norm", 0.025)),
            dpi=int(raster_cfg.get("dpi", 220)),
        )
        os.replace(out_path + ".tmp.pdf", out_path)
        summary["cleaned_raster_pages"] = cleaned

    return summary
