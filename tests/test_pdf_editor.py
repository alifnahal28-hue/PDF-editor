"""Comprehensive unit and integration tests for OmniPDF Studio."""

from __future__ import annotations

import io
import os

import numpy as np
import pikepdf
import pymupdf
import pytest
from PIL import Image

from app import ocr_engine, pdf_editor_engine, pdf_inspector, sample_generator, watermark_engine
from app.server import create_app


def _make_png(color=(15, 118, 110, 255), size=(80, 50)) -> bytes:
    img = Image.new("RGBA", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_detect_and_remove_all_five_structural_watermarks(tmp_path):
    demo_pdf = str(tmp_path / "demo.pdf")
    cleaned_pdf = str(tmp_path / "cleaned.pdf")
    sample_generator.generate_demo_pdf(demo_pdf)

    scan = watermark_engine.detect_watermarks(demo_pdf)
    cands = scan["candidates"]
    categories = {c["category"] for c in cands}
    assert "ocg" in categories
    assert "xobject" in categories
    assert "annotation" in categories
    assert "image" in categories
    assert "text" in categories or "repeated_text" in categories
    # OCG Watermark_Draft_Layer must be high-confidence recommended even with underscores
    ocg_cands = [c for c in cands if c["category"] == "ocg"]
    assert ocg_cands and ocg_cands[0]["recommended"] is True
    # Body prose mentioning the word "watermark" must NOT be flagged as a watermark candidate
    assert all("This document demonstrates" not in c["title"] for c in cands)

    # Build removal plan from detected recommended candidates (including remove_all_faint_or_diag like 1-Click Auto Remove)
    plan = {
        "annot_xrefs": [c["payload"]["xref"] for c in cands if c["category"] == "annotation"],
        "ocg_xrefs": [c["payload"]["ocg_xref"] for c in cands if c["category"] == "ocg"],
        "xobject_objgens": [c["payload"]["objgen"] for c in cands if c["category"] == "xobject" and c["recommended"]],
        "image_xrefs": [c["payload"]["image_xref"] for c in cands if c["category"] == "image" and c["recommended"]],
        "text_exact": [c["payload"]["text"] for c in cands if c["category"] in ("text", "repeated_text") and c["recommended"]],
        "remove_watermark_annots": True,
        "remove_all_faint_or_diag": True,
    }
    res = watermark_engine.remove_watermarks(demo_pdf, cleaned_pdf, plan)
    assert res["removed_annots"] >= 2
    assert res["removed_ocgs"] >= 1
    assert res["removed_ops"] > 0

    with pymupdf.open(cleaned_pdf) as doc:
        assert len(doc) == 2
        full_text = "\n".join(p.get_text() for p in doc)
        # All watermark texts should be gone
        assert "CONFIDENTIAL" not in full_text
        assert "DRAFT COPY" not in full_text
        assert "SAMPLE XOBJECT" not in full_text
        # Real body text (including sentence mentioning "watermark removal") must remain intact
        assert "Quarterly Engineering Report" in full_text
        assert "Executive Summary" in full_text
        assert "This document demonstrates OmniPDF Studio" in full_text
        assert "Latency Reduction" in full_text
        assert "42.5%" in full_text
        # Watermark stamp annotations gone, normal editor sticky note still intact on page 0
        p0_annots = list(doc[0].annots() or [])
        assert all("WATERMARK" not in (a.info.get("content", "")) for a in p0_annots)
        assert any("Verify Q4 numbers" in (a.info.get("content", "")) for a in p0_annots)
        # Only logo image should remain on page 0 (watermark image removed)
        assert len(doc[0].get_images()) == 1
        assert len(doc.get_ocgs()) == 0


def test_scanned_watermark_tint_and_inpaint_and_ocr(tmp_path):
    scanned_pdf = str(tmp_path / "scanned.pdf")
    tint_clean_pdf = str(tmp_path / "tint_clean.pdf")
    inpaint_clean_pdf = str(tmp_path / "inpaint_clean.pdf")
    ocr_pdf = str(tmp_path / "ocr.pdf")

    sample_generator.generate_scanned_demo_pdf(scanned_pdf)
    scan = watermark_engine.detect_watermarks(scanned_pdf)
    assert 0 in scan["scanned_pages"]

    # Measure red-tinted pixels before cleaning
    def _count_red_pixels(path: str) -> int:
        png = pdf_inspector.render_page_png(path, 0, zoom=1.0)
        arr = np.array(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.int16)
        red_mask = (arr[:, :, 0] - arr[:, :, 1] > 25) & (arr[:, :, 0] - arr[:, :, 2] > 25)
        return int(np.sum(red_mask))

    red_before = _count_red_pixels(scanned_pdf)
    assert red_before > 500

    watermark_engine.remove_watermarks(
        scanned_pdf,
        tint_clean_pdf,
        {"raster_cleanup": {"enabled": True, "mode": "tint", "tint_strength": 0.6, "pages": [0]}},
    )
    red_after = _count_red_pixels(tint_clean_pdf)
    assert red_after < red_before * 0.05

    # Test brush inpaint mode
    watermark_engine.remove_watermarks(
        scanned_pdf,
        inpaint_clean_pdf,
        {
            "raster_cleanup": {
                "enabled": True,
                "mode": "inpaint",
                "inpaint_boxes_norm": [[0.1, 0.27, 0.9, 0.42]],
                "pages": [0],
            }
        },
    )
    assert _count_red_pixels(inpaint_clean_pdf) < red_before * 0.1

    # Test offline RapidOCR on cleaned scanned PDF
    ocr_res = ocr_engine.apply_ocr_to_page(tint_clean_pdf, ocr_pdf, 0, mode="searchable", dpi=180)
    assert ocr_res["count"] >= 2
    with pymupdf.open(ocr_pdf) as doc:
        txt = doc[0].get_text().upper()
        assert "CONTRACT" in txt or "AGREEMENT" in txt or "SCOPE" in txt


def test_text_image_vector_form_page_and_stream_editing(tmp_path):
    pdf1 = str(tmp_path / "base.pdf")
    pdf2 = str(tmp_path / "step.pdf")
    sample_generator.generate_demo_pdf(pdf1)

    # 1. Inspect & edit text
    pdata = pdf_inspector.inspect_page(pdf1, 0)
    target_span = next(s for s in pdata["text_spans"] if "Latency Reduction" in s["text"])
    pdf_editor_engine.edit_text_element(
        pdf1,
        pdf2,
        page_index=0,
        old_bbox=target_span["bbox"],
        new_text="P99 Latency Drop",
        font="tiro",
        fontsize=11.0,
        color="#1d4ed8",
        bold=True,
    )
    with pymupdf.open(pdf2) as doc:
        t = doc[0].get_text()
        assert "P99 Latency Drop" in t
        assert "Latency Reduction" not in t
        assert "42.5%" in t

    # 2. Add & Delete text
    pdf3 = str(tmp_path / "step3.pdf")
    pdf_editor_engine.add_text_element(pdf2, pdf3, 0, 60, 500, "Custom Inserted Heading", fontsize=15, color="#16a34a", bold=True)
    pdata3 = pdf_inspector.inspect_page(pdf3, 0)
    ins_span = next(s for s in pdata3["text_spans"] if "Custom Inserted Heading" in s["text"])
    pdf4 = str(tmp_path / "step4.pdf")
    pdf_editor_engine.delete_text_element(pdf3, pdf4, 0, ins_span["bbox"])
    with pymupdf.open(pdf4) as doc:
        assert "Custom Inserted Heading" not in doc[0].get_text()

    # 3. Images: Add, Transform, Replace, Delete
    pdf5 = str(tmp_path / "step5.pdf")
    img_a = _make_png((255, 0, 0, 255), (60, 40))
    img_b = _make_png((0, 0, 255, 255), (60, 40))
    pdf_editor_engine.add_image_element(pdf4, pdf5, 0, img_a, [100, 420, 180, 480], opacity=0.8)
    pdata5 = pdf_inspector.inspect_page(pdf5, 0)
    added_img = min(pdata5["images"], key=lambda im: abs(im["bbox"][0] - 100) + abs(im["bbox"][1] - 420))

    pdf6 = str(tmp_path / "step6.pdf")
    pdf_editor_engine.transform_image_element(
        pdf5, pdf6, 0, added_img["xref"], added_img["bbox"], [120, 440, 220, 510], flip_h=True, grayscale=True
    )
    pdata6 = pdf_inspector.inspect_page(pdf6, 0)
    moved_img = min(pdata6["images"], key=lambda im: abs(im["bbox"][0] - 120) + abs(im["bbox"][1] - 440))
    assert abs(moved_img["bbox"][0] - 120) < 3

    pdf7 = str(tmp_path / "step7.pdf")
    pdf_editor_engine.replace_image_element(pdf6, pdf7, 0, moved_img["bbox"], img_b, moved_img["xref"])
    pdf8 = str(tmp_path / "step8.pdf")
    pdata7 = pdf_inspector.inspect_page(pdf7, 0)
    rep_img = min(pdata7["images"], key=lambda im: abs(im["bbox"][0] - 120) + abs(im["bbox"][1] - 440))
    pdf_editor_engine.delete_image_element(pdf7, pdf8, 0, rep_img["bbox"], rep_img["xref"])
    assert len(pdf_inspector.inspect_page(pdf8, 0)["images"]) == len(pdata["images"])

    # 4. Vectors: Add shapes + Edit vector + Delete vector
    pdf9 = str(tmp_path / "step9.pdf")
    pdf_editor_engine.add_shape_element(
        pdf8, pdf9, 0, "rect", bbox=[60, 520, 180, 580], stroke_color="#dc2626", fill_color="#fef08a", stroke_width=3.0
    )
    pdata9 = pdf_inspector.inspect_page(pdf9, 0)
    new_vec = min(pdata9["drawings"], key=lambda d: abs(d["bbox"][0] - 60) + abs(d["bbox"][1] - 520))
    pdf10 = str(tmp_path / "step10.pdf")
    pdf_editor_engine.edit_vector_element(
        pdf9, pdf10, 0, new_vec["index"], new_vec["bbox"], new_bbox=[70, 530, 210, 600], stroke_color="#059669"
    )
    pdata10 = pdf_inspector.inspect_page(pdf10, 0)
    edited_vec = min(pdata10["drawings"], key=lambda d: abs(d["bbox"][0] - 70) + abs(d["bbox"][1] - 530))
    assert edited_vec["color"] == "#059669"

    pdf11 = str(tmp_path / "step11.pdf")
    pdf_editor_engine.delete_vector_element(pdf10, pdf11, 0, edited_vec["bbox"])

    # 5. Forms, Annotations, Metadata, Page Ops, Raw Stream
    pdata11 = pdf_inspector.inspect_page(pdf11, 0)
    txt_widget = next(w for w in pdata11["widgets"] if w["field_name"] == "reviewer_name")
    pdf12 = str(tmp_path / "step12.pdf")
    pdf_editor_engine.update_widget_value(pdf11, pdf12, 0, txt_widget["xref"], "Bob Vance")
    pdata12 = pdf_inspector.inspect_page(pdf12, 0)
    assert next(w for w in pdata12["widgets"] if w["field_name"] == "reviewer_name")["field_value"] == "Bob Vance"

    pdf13 = str(tmp_path / "step13.pdf")
    pdf_editor_engine.update_metadata(pdf12, pdf13, {"title": "Edited Title", "author": "Tester"})
    pdf14 = str(tmp_path / "step14.pdf")
    pdf_editor_engine.rotate_page(pdf13, pdf14, 0, 90)
    pdf15 = str(tmp_path / "step15.pdf")
    pdf_editor_engine.duplicate_page(pdf14, pdf15, 0)
    pdf16 = str(tmp_path / "step16.pdf")
    pdf_editor_engine.insert_blank_page(pdf15, pdf16, 1)
    with pymupdf.open(pdf16) as doc:
        assert len(doc) == 4
        assert doc.metadata["title"] == "Edited Title"
        assert doc[0].rotation == 90

    # Raw stream roundtrip validation
    stream_txt = pdf_inspector.get_raw_content_stream(pdf16, 0)
    assert len(stream_txt) > 10
    pdf17 = str(tmp_path / "step17.pdf")
    res_stream = pdf_editor_engine.update_raw_stream(pdf16, pdf17, 0, stream_txt)
    assert res_stream["ok"] is True


def test_flask_api_session_undo_redo_and_export(tmp_path):
    app = create_app(sessions_root=str(tmp_path / "sessions"))
    client = app.test_client()

    # Load homepage (Canva-style Home + Studio v2.0.0)
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert b"OmniPDF" in r_home.data
    assert b"2.0.0" in r_home.data
    assert b"Recent Projects" in r_home.data
    assert b"Upload PDF File" in r_home.data
    assert b"contextToolbar" in r_home.data

    r_health = client.get("/healthz")
    assert r_health.status_code == 200
    assert r_health.get_json() == {"ok": True, "version": "2.0.0"}

    # Create demo watermarked session
    r_demo = client.post("/api/sessions/demo", json={"kind": "vector"})
    assert r_demo.status_code == 200
    doc = r_demo.get_json()
    sid = doc["session_id"]
    assert doc["page_count"] == 2
    assert doc["can_undo"] is False

    # Scan watermarks
    r_wm = client.get(f"/api/sessions/{sid}/watermarks")
    assert r_wm.status_code == 200
    cands = r_wm.get_json()["candidates"]
    assert len(cands) >= 4

    # Remove watermarks
    plan = {
        "annot_xrefs": [c["payload"]["xref"] for c in cands if c["category"] == "annotation"],
        "ocg_xrefs": [c["payload"]["ocg_xref"] for c in cands if c["category"] == "ocg"],
        "xobject_objgens": [c["payload"]["objgen"] for c in cands if c["category"] == "xobject" and c["recommended"]],
        "image_xrefs": [c["payload"]["image_xref"] for c in cands if c["category"] == "image" and c["recommended"]],
        "text_exact": [c["payload"]["text"] for c in cands if c["category"] in ("text", "repeated_text") and c["recommended"]],
    }
    r_clean = client.post(f"/api/sessions/{sid}/watermarks/remove", json=plan)
    assert r_clean.status_code == 200
    assert r_clean.get_json()["doc"]["can_undo"] is True

    # Render cleaned page PNG
    r_png = client.get(f"/api/sessions/{sid}/pages/0/render?zoom=1.0")
    assert r_png.status_code == 200
    assert r_png.data[:8] == b"\x89PNG\r\n\x1a\n"

    # Undo -> watermarks restored, Redo -> watermarks removed again
    r_undo = client.post(f"/api/sessions/{sid}/undo")
    assert r_undo.status_code == 200
    assert r_undo.get_json()["can_redo"] is True

    r_redo = client.post(f"/api/sessions/{sid}/redo")
    assert r_redo.status_code == 200
    assert r_redo.get_json()["can_undo"] is True

    # Download final PDF
    r_dl = client.get(f"/api/sessions/{sid}/download")
    assert r_dl.status_code == 200
    assert r_dl.data.startswith(b"%PDF")


def test_start_menu_recent_projects_persistence_and_caching(tmp_path):
    sessions_dir = str(tmp_path / "persistent_projects")
    app1 = create_app(sessions_root=sessions_dir)
    c1 = app1.test_client()

    # Upload a PDF file via Start Menu upload endpoint
    pdf_src = str(tmp_path / "upload_src.pdf")
    sample_generator.generate_demo_pdf(pdf_src)
    with open(pdf_src, "rb") as f:
        r_up = c1.post(
            "/api/sessions/upload",
            data={"file": (f, "client_proposal.pdf")},
            content_type="multipart/form-data",
        )
    assert r_up.status_code == 200
    up_doc = r_up.get_json()
    sid = up_doc["session_id"]
    assert "page_data" in up_doc
    assert "revision" in up_doc

    # Mutation returns updated doc AND page_data in one single roundtrip
    r_add = c1.post(
        f"/api/sessions/{sid}/text/add",
        json={"page_index": 0, "x": 60, "y": 420, "text": "Persistent Note", "active_page": 0},
    )
    assert r_add.status_code == 200
    add_json = r_add.get_json()
    assert "page_data" in add_json
    assert any("Persistent Note" in sp["text"] for sp in add_json["page_data"]["text_spans"])

    # Rename project and check Recent Projects listing + thumbnail
    r_ren = c1.post(f"/api/projects/{sid}/rename", json={"filename": "renamed_proposal.pdf"})
    assert r_ren.status_code == 200
    assert r_ren.get_json()["project"]["filename"] == "renamed_proposal.pdf"

    r_list = c1.get("/api/projects")
    assert r_list.status_code == 200
    projs = r_list.get_json()["projects"]
    assert len(projs) == 1
    assert projs[0]["project_id"] == sid
    assert projs[0]["filename"] == "renamed_proposal.pdf"

    r_thumb = c1.get(projs[0]["thumb_url"])
    assert r_thumb.status_code == 200
    assert r_thumb.data[:8] == b"\x89PNG\r\n\x1a\n"

    # Simulate full server restart with a brand-new Flask app instance pointing to same root
    app2 = create_app(sessions_root=sessions_dir)
    c2 = app2.test_client()
    r_list2 = c2.get("/api/projects")
    assert r_list2.status_code == 200
    assert len(r_list2.get_json()["projects"]) == 1

    # Reopen persisted project from Start Menu and confirm edited text survived restart
    r_reopen = c2.post(f"/api/projects/{sid}/open", json={"page_index": 0})
    assert r_reopen.status_code == 200
    reopen_doc = r_reopen.get_json()
    assert reopen_doc["filename"] == "renamed_proposal.pdf"
    assert any("Persistent Note" in sp["text"] for sp in reopen_doc["page_data"]["text_spans"])

    # Delete project from Start Menu
    r_del = c2.delete(f"/api/projects/{sid}")
    assert r_del.status_code == 200
    assert c2.get("/api/projects").get_json()["projects"] == []


def test_bug_fixes_vector_text_smask_multiline_crop_and_api_hardening(tmp_path):
    # 1. Deleting a vector box around text must keep enclosed text intact
    demo_pdf = str(tmp_path / "demo.pdf")
    vec_del_pdf = str(tmp_path / "vec_del.pdf")
    sample_generator.generate_demo_pdf(demo_pdf)
    pdata = pdf_inspector.inspect_page(demo_pdf, 0)
    table_box = next(dr for dr in pdata["drawings"] if abs(dr["bbox"][0] - 45) < 2 and abs(dr["bbox"][1] - 225) < 2)
    pdf_editor_engine.delete_vector_element(demo_pdf, vec_del_pdf, 0, table_box["bbox"])
    with pymupdf.open(vec_del_pdf) as doc:
        txt = doc[0].get_text()
        assert "Latency Reduction" in txt
        assert "42.5%" in txt

    # 2. Transforming a transparent image preserves /SMask alpha transparency (corner stays white, not black)
    blank_pdf = str(tmp_path / "blank.pdf")
    img_pdf = str(tmp_path / "img.pdf")
    tx_img_pdf = str(tmp_path / "tx_img.pdf")
    pdf_editor_engine.create_blank_pdf(blank_pdf)
    rgba = Image.new("RGBA", (60, 60), (0, 0, 0, 0))
    for x in range(20, 40):
        for y in range(20, 40):
            rgba.putpixel((x, y), (0, 128, 255, 220))
    buf = io.BytesIO()
    rgba.save(buf, format="PNG")
    pdf_editor_engine.add_image_element(blank_pdf, img_pdf, 0, buf.getvalue(), [100, 100, 160, 160])
    im = pdf_inspector.inspect_page(img_pdf, 0)["images"][0]
    pdf_editor_engine.transform_image_element(img_pdf, tx_img_pdf, 0, im["xref"], im["bbox"], [120, 120, 180, 180], brightness=1.1)
    rendered = Image.open(io.BytesIO(pdf_inspector.render_page_png(tx_img_pdf, 0, zoom=1.0))).convert("RGB")
    assert rendered.getpixel((122, 122)) == (255, 255, 255)

    # 3. Multiline edit on a narrow text span must never drop overflowing words
    txt_pdf = str(tmp_path / "txt.pdf")
    txt_multi_pdf = str(tmp_path / "txt_multi.pdf")
    pdf_editor_engine.add_text_element(blank_pdf, txt_pdf, 0, 80, 100, "Hi", fontsize=12)
    sp = pdf_inspector.inspect_page(txt_pdf, 0)["text_spans"][0]
    pdf_editor_engine.edit_text_element(txt_pdf, txt_multi_pdf, 0, sp["bbox"], "Hi\nSuperLongWordThatExceedsOldWidth", fontsize=12)
    with pymupdf.open(txt_multi_pdf) as doc:
        out_txt = doc[0].get_text()
        assert "SuperLongWordThatExceedsOldWidth" in out_txt

    # 4. Cropping a rotated page (90 deg) and double-cropping keep display coordinates aligned
    rot_pdf = str(tmp_path / "rot.pdf")
    crop1_pdf = str(tmp_path / "crop1.pdf")
    crop2_pdf = str(tmp_path / "crop2.pdf")
    pdf_editor_engine.rotate_page(demo_pdf, rot_pdf, 0, 90)
    rot_pdata = pdf_inspector.inspect_page(rot_pdf, 0)
    # Crop around a real rotated span in display coords and verify the text stays inside the cropped page
    target_span = next(s for s in rot_pdata["text_spans"] if "Quarterly Engineering Report" in s["text"])
    sb = target_span["bbox"]
    pdf_editor_engine.crop_page(rot_pdf, crop1_pdf, 0, [max(0, sb[0] - 25), max(0, sb[1] - 25), sb[2] + 25, sb[3] + 25])
    with pymupdf.open(crop1_pdf) as doc:
        assert doc[0].rect.width < 500
        assert "Quarterly Engineering Report" in doc[0].get_text()
    # Second crop relative to already-cropped page shrinks to [10, 10, 70, 120] -> 60 x 110
    pdf_editor_engine.crop_page(crop1_pdf, crop2_pdf, 0, [10, 10, 70, 120])
    with pymupdf.open(crop2_pdf) as doc:
        assert abs(doc[0].rect.width - 60) < 2
        assert abs(doc[0].rect.height - 110) < 2

    # 5. API hardening: cache immutability, invalid regex -> 400, path traversal -> 400, extract cleanup
    app = create_app(sessions_root=str(tmp_path / "hardening_sessions"))
    client = app.test_client()
    r_demo = client.post("/api/sessions/demo", json={"kind": "vector"})
    assert r_demo.status_code == 200
    sid = r_demo.get_json()["session_id"]

    r_info = client.get(f"/api/sessions/{sid}/info")
    assert r_info.status_code == 200
    assert "page_data" not in r_info.get_json()

    r_bad_re = client.post(f"/api/sessions/{sid}/watermarks/remove", json={"text_regex": "[unclosed"})
    assert r_bad_re.status_code == 400

    r_bad_pid = client.post("/api/projects/..evil/open", json={})
    assert r_bad_pid.status_code == 400

    r_missing_route = client.post("/api/projects/..%2Fevil/open", json={})
    assert r_missing_route.status_code == 404

    r_ext = client.post(f"/api/sessions/{sid}/pages/extract", json={"pages": [0]})
    assert r_ext.status_code == 200
    assert r_ext.data.startswith(b"%PDF")
    assert not any(fn.startswith("extract_") for fn in os.listdir(os.path.join(str(tmp_path / "hardening_sessions"), sid)))

