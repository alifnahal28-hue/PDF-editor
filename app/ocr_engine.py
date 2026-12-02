"""Offline OCR engine using RapidOCR to make scanned PDFs searchable or editable."""

from __future__ import annotations

import io
from typing import Any

import cv2
import numpy as np
import pymupdf
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

from app.pdf_utils import resolve_font_spec

_OCR_INSTANCE: RapidOCR | None = None


def _get_ocr() -> RapidOCR:
    global _OCR_INSTANCE
    if _OCR_INSTANCE is None:
        _OCR_INSTANCE = RapidOCR()
    return _OCR_INSTANCE


def run_ocr_on_page(pdf_path: str, page_index: int, dpi: int = 200) -> list[dict[str, Any]]:
    """Run RapidOCR on a PDF page and return detected lines in PDF point coordinates."""
    scale = dpi / 72.0
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
        bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)

    ocr = _get_ocr()
    raw_res, _ = ocr(bgr)
    items: list[dict[str, Any]] = []
    if not raw_res:
        return items

    for idx, entry in enumerate(raw_res):
        poly, text, conf = entry[0], str(entry[1]), float(entry[2])
        if not text.strip():
            continue
        xs = [float(p[0]) / scale for p in poly]
        ys = [float(p[1]) / scale for p in poly]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        est_size = max(7.0, round((y1 - y0) * 0.78, 1))
        items.append(
            {
                "id": f"ocr_{page_index}_{idx}",
                "text": text,
                "bbox": [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)],
                "confidence": round(conf, 3),
                "estimated_fontsize": est_size,
            }
        )
    return items


def apply_ocr_to_page(
    pdf_path: str,
    out_path: str,
    page_index: int,
    mode: str = "searchable",
    dpi: int = 200,
) -> dict[str, Any]:
    """Embed OCR text onto a scanned PDF page as either an invisible layer (`searchable`)
    or clean editable vector text (`editable`, inpainting scanned glyph pixels first).
    """
    items = run_ocr_on_page(pdf_path, page_index, dpi=dpi)
    if not items:
        with pymupdf.open(pdf_path) as doc:
            doc.save(out_path, deflate=True, garbage=3)
        return {"ok": True, "count": 0, "items": []}

    scale = dpi / 72.0
    code, ttf_path = resolve_font_spec("helv")
    fontname = f"F_{code}" if ttf_path else code

    with pymupdf.open(pdf_path) as doc:
        page = doc[page_index]
        rect = page.rect

        if mode == "editable":
            # Inpaint detected text boxes on the page image so clean vector text replaces raster glyphs
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
            bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
            h, w = bgr.shape[:2]
            mask = np.zeros((h, w), dtype=np.uint8)
            for it in items:
                x0, y0, x1, y1 = it["bbox"]
                cv2.rectangle(
                    mask,
                    (max(0, int(x0 * scale) - 2), max(0, int(y0 * scale) - 2)),
                    (min(w, int(x1 * scale) + 2), min(h, int(y1 * scale) + 2)),
                    255,
                    -1,
                )
            bgr_clean = cv2.inpaint(bgr, mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
            rgb_clean = cv2.cvtColor(bgr_clean, cv2.COLOR_BGR2RGB)
            buf = io.BytesIO()
            Image.fromarray(rgb_clean).save(buf, format="PNG", optimize=True)

            new_page = doc.new_page(pno=page_index, width=rect.width, height=rect.height)
            new_page.insert_image(pymupdf.Rect(0, 0, rect.width, rect.height), stream=buf.getvalue())
            doc.delete_page(page_index + 1)
            page = doc[page_index]

        render_mode = 3 if mode == "searchable" else 0
        for it in items:
            x0, y0, x1, y1 = it["bbox"]
            fs = it["estimated_fontsize"]
            pt = pymupdf.Point(x0, y0 + fs * 0.84)
            page.insert_text(
                pt,
                it["text"],
                fontsize=fs,
                fontname=fontname,
                fontfile=ttf_path,
                color=(0.05, 0.05, 0.08),
                render_mode=render_mode,
            )

        doc.save(out_path, deflate=True, garbage=3)

    return {"ok": True, "count": len(items), "items": items}
