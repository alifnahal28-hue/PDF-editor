"""Unit tests for ocr_engine.py and projects_store.py."""

from __future__ import annotations

import os

import pymupdf
import pytest

from app import ocr_engine
from app.projects_store import ProjectStore


def _make_sample_pdf(path: str, pages: int = 1) -> None:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=300, height=300)
        page.insert_text((40, 80), f"Page {i + 1}", fontsize=14)
    doc.save(path)
    doc.close()


def test_project_store_validate_id():
    assert ProjectStore.validate_id("proj_123-abc") == "proj_123-abc"
    for bad in ("", "../etc", "has space", "a" * 65, "bad/slash"):
        with pytest.raises(ValueError):
            ProjectStore.validate_id(bad)


def test_project_store_sanitize_filename():
    assert ProjectStore.sanitize_filename("../../evil/report:2026?.pdf") == "report_2026_.pdf"
    assert ProjectStore.sanitize_filename("..\\.\\hidden") == "hidden.pdf"
    assert ProjectStore.sanitize_filename("   ") == "document.pdf"
    assert ProjectStore.sanitize_filename("normal_file.PDF") == "normal_file.pdf"


def test_project_store_crud_and_pruning(tmp_path):
    store = ProjectStore(str(tmp_path / "projects"))
    assert store.list_projects() == []

    pdf1 = str(tmp_path / "one.pdf")
    pdf2 = str(tmp_path / "two.pdf")
    _make_sample_pdf(pdf1, pages=2)
    _make_sample_pdf(pdf2, pages=1)

    rec1 = store.upsert_project("p1", "one.pdf", pdf1, last_action="Uploaded")
    assert rec1["project_id"] == "p1"
    assert rec1["page_count"] == 2
    assert os.path.isfile(os.path.join(store.root_dir, "p1", "thumb.png"))

    store.upsert_project("p2", "two.pdf", pdf2, last_action="Created")
    listed = store.list_projects()
    assert [r["project_id"] for r in listed] == ["p2", "p1"]

    # Delete p1's latest.pdf on disk and verify list_projects prunes it
    os.remove(os.path.join(store.root_dir, "p1", "latest.pdf"))
    pruned = store.list_projects()
    assert [r["project_id"] for r in pruned] == ["p2"]


def test_ocr_engine_run_and_apply_mocked(tmp_path, monkeypatch):
    src = str(tmp_path / "scan.pdf")
    out_empty = str(tmp_path / "out_empty.pdf")
    out_search = str(tmp_path / "out_search.pdf")
    out_edit = str(tmp_path / "out_edit.pdf")
    _make_sample_pdf(src, pages=1)

    # 1. Empty OCR result
    monkeypatch.setattr(ocr_engine, "_get_ocr", lambda: (lambda _bgr: (None, None)))
    assert ocr_engine.run_ocr_on_page(src, 0, dpi=72) == []
    res_empty = ocr_engine.apply_ocr_to_page(src, out_empty, 0, mode="searchable", dpi=72)
    assert res_empty == {"ok": True, "count": 0, "items": []}
    assert os.path.isfile(out_empty)

    # 2. Non-empty OCR result
    fake_raw = [
        ([[10, 20], [110, 20], [110, 40], [10, 40]], "Scanned Invoice", 0.985),
        ([[10, 50], [80, 50], [80, 70], [10, 70]], "   ", 0.5),  # whitespace skipped
    ]
    monkeypatch.setattr(ocr_engine, "_get_ocr", lambda: (lambda _bgr: (fake_raw, None)))

    items = ocr_engine.run_ocr_on_page(src, 0, dpi=72)
    assert len(items) == 1
    assert items[0]["text"] == "Scanned Invoice"
    assert items[0]["confidence"] == 0.985

    res_search = ocr_engine.apply_ocr_to_page(src, out_search, 0, mode="searchable", dpi=72)
    assert res_search["ok"] is True
    assert res_search["count"] == 1
    with pymupdf.open(out_search) as doc:
        assert "Scanned Invoice" in doc[0].get_text().replace("\xa0", " ")

    res_edit = ocr_engine.apply_ocr_to_page(src, out_edit, 0, mode="editable", dpi=72)
    assert res_edit["ok"] is True
    assert res_edit["count"] == 1
    with pymupdf.open(out_edit) as doc:
        assert "Scanned Invoice" in doc[0].get_text().replace("\xa0", " ")
