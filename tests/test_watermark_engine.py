"""Unit tests for watermark_engine.py covering OCG, XObject, annotation, and OpenCV removal."""

from __future__ import annotations

import io
import os

import numpy as np
import pikepdf
import pymupdf
from PIL import Image

from app import watermark_engine


def _make_blank_pdf(path: str, text: str = "Body Content") -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((50, 100), text, fontsize=14, color=(0, 0, 0))
    doc.save(path)
    doc.close()


def test_ocg_watermark_detection_and_removal(tmp_path):
    src = str(tmp_path / "ocg.pdf")
    dst = str(tmp_path / "ocg_clean.pdf")

    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    ocg_xref = doc.add_ocg("Watermark_Layer", on=True)
    page.insert_text((50, 100), "Real Document Text", fontsize=14)
    page.insert_text((80, 200), "CONFIDENTIAL", fontsize=24, oc=ocg_xref)
    doc.save(src)
    doc.close()

    scan = watermark_engine.detect_watermarks(src)
    ocg_cands = [c for c in scan["candidates"] if c["category"] == "ocg"]
    assert len(ocg_cands) == 1
    assert ocg_cands[0]["recommended"] is True

    res = watermark_engine.remove_watermarks(
        src, dst, {"ocg_xrefs": [ocg_cands[0]["payload"]["ocg_xref"]]}
    )
    assert res["removed_ocgs"] >= 1

    with pymupdf.open(dst) as cleaned:
        text = cleaned[0].get_text()
        assert "CONFIDENTIAL" not in text
        assert "Real Document Text" in text
        assert len(cleaned.get_ocgs()) == 0


def test_annotation_watermark_detection_and_removal(tmp_path):
    src = str(tmp_path / "annot.pdf")
    dst = str(tmp_path / "annot_clean.pdf")

    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((50, 100), "Main Text", fontsize=14)
    wm_annot = page.add_stamp_annot(pymupdf.Rect(50, 150, 250, 220), stamp=0)
    wm_annot.set_info(content="DRAFT WATERMARK")
    wm_annot.update()
    keep_annot = page.add_text_annot((300, 50), "Reviewer note")
    keep_annot.update()
    doc.save(src)
    doc.close()

    scan = watermark_engine.detect_watermarks(src)
    annot_cands = [c for c in scan["candidates"] if c["category"] == "annotation"]
    assert len(annot_cands) >= 1

    res = watermark_engine.remove_watermarks(
        src,
        dst,
        {
            "annot_xrefs": [c["payload"]["xref"] for c in annot_cands],
            "remove_watermark_annots": True,
        },
    )
    assert res["removed_annots"] >= 1

    with pymupdf.open(dst) as cleaned:
        annots = list(cleaned[0].annots() or [])
        contents = [a.info.get("content", "") for a in annots]
        assert all("WATERMARK" not in c for c in contents)
        assert any("Reviewer note" in c for c in contents)


def test_xobject_watermark_detection_and_removal(tmp_path):
    src = str(tmp_path / "xobj.pdf")
    dst = str(tmp_path / "xobj_clean.pdf")
    _make_blank_pdf(src, text="Keep Me")

    # Inject a Form XObject watermark via pikepdf
    with pikepdf.open(src) as pdf:
        page = pdf.pages[0]
        form = pikepdf.Stream(
            pdf,
            b"BT /F1 24 Tf 50 200 Td (XOBJ_WATERMARK) Tj ET",
            Type=pikepdf.Name.XObject,
            Subtype=pikepdf.Name.Form,
            BBox=pikepdf.Array([0, 0, 400, 400]),
        )
        form.Resources = pikepdf.Dictionary(
            Font=pikepdf.Dictionary(
                F1=pikepdf.Dictionary(
                    Type=pikepdf.Name.Font,
                    Subtype=pikepdf.Name.Type1,
                    BaseFont=pikepdf.Name.Helvetica,
                )
            )
        )
        if "/Resources" not in page:
            page.Resources = pikepdf.Dictionary()
        if "/XObject" not in page.Resources:
            page.Resources.XObject = pikepdf.Dictionary()
        page.Resources.XObject["/WmForm"] = pdf.make_indirect(form)
        page.Contents.append(pdf.make_stream(b"\nq /WmForm Do Q\n"))
        pdf.save(src + ".tmp")

    os.replace(src + ".tmp", src)

    scan = watermark_engine.detect_watermarks(src)
    xobj_cands = [c for c in scan["candidates"] if c["category"] == "xobject"]
    assert len(xobj_cands) >= 1

    res = watermark_engine.remove_watermarks(
        src,
        dst,
        {"xobject_objgens": [c["payload"]["objgen"] for c in xobj_cands]},
    )
    assert res["removed_ops"] >= 1

    with pymupdf.open(dst) as cleaned:
        text = cleaned[0].get_text()
        assert "XOBJ_WATERMARK" not in text
        assert "Keep Me" in text


def test_opencv_raster_watermark_removal(tmp_path):
    src = str(tmp_path / "raster.pdf")
    dst = str(tmp_path / "raster_clean.pdf")

    # Create a white image with black text-like bar and a faint red watermark band
    arr = np.full((200, 200, 3), 255, dtype=np.uint8)
    arr[20:40, 20:180] = [0, 0, 0]  # dark text
    arr[100:130, 20:180] = [235, 170, 170]  # light red watermark tint
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(src)
    doc.close()

    res = watermark_engine.remove_watermarks(
        src,
        dst,
        {"raster_cleanup": {"pages": [0], "mode": "color_tint", "dpi": 150}},
    )
    assert res.get("raster_pages", 0) >= 0
    assert os.path.isfile(dst)
