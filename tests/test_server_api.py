"""Flask API integration tests for app/server.py."""

from __future__ import annotations

import io
import os
from concurrent.futures import ThreadPoolExecutor

import pymupdf
import pytest

from app.server import create_app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OMNIPDF_DATA_DIR", str(tmp_path / "data"))
    app = create_app()
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _pdf_bytes(text: str = "Hello API") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text((40, 80), text, fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


def test_upload_validation(client):
    # Missing file
    res_missing = client.post("/api/sessions/upload", data={})
    assert res_missing.status_code == 400

    # Invalid / corrupt PDF bytes (missing %PDF- magic header -> 400)
    res_bad = client.post(
        "/api/sessions/upload",
        data={"file": (io.BytesIO(b"not a pdf"), "bad.pdf")},
        content_type="multipart/form-data",
    )
    assert res_bad.status_code == 400
    assert "valid PDF" in res_bad.get_json()["error"]

    # Path traversal / unsafe filename is sanitized on upload
    res_name = client.post(
        "/api/sessions/upload",
        data={"file": (io.BytesIO(_pdf_bytes("Clean")), "../../weird<name>.pdf")},
        content_type="multipart/form-data",
    )
    assert res_name.status_code == 200
    assert res_name.get_json()["filename"] == "weird_name_.pdf"


def test_max_content_length_enforced(tmp_path):
    app = create_app(sessions_root=str(tmp_path / "max_len"), max_content_length=512)
    app.config["TESTING"] = True
    with app.test_client() as c:
        oversized = b"%PDF-1.4\n" + b"0" * 1024
        res = c.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(oversized), "big.pdf")},
            content_type="multipart/form-data",
        )
        assert res.status_code == 413


def test_session_undo_redo_and_error_handling(client):
    # Unknown session returns 404
    assert client.get("/api/sessions/nonexistent/info").status_code == 404
    assert client.post("/api/sessions/nonexistent/undo").status_code == 404

    # Valid upload
    res_up = client.post(
        "/api/sessions/upload",
        data={"file": (io.BytesIO(_pdf_bytes("Initial")), "doc.pdf")},
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 200
    data = res_up.get_json()
    sid = data["session_id"]
    assert data["can_undo"] is False
    assert data["can_redo"] is False

    # Undo when nothing to undo -> 400
    res_undo_empty = client.post(f"/api/sessions/{sid}/undo")
    assert res_undo_empty.status_code == 400

    # Perform an edit (rotate page)
    res_edit = client.post(
        f"/api/sessions/{sid}/pages/rotate",
        json={"page_index": 0, "angle": 90},
    )
    assert res_edit.status_code == 200
    info_after_edit = client.get(f"/api/sessions/{sid}/info").get_json()
    assert info_after_edit["can_undo"] is True
    assert info_after_edit["can_redo"] is False

    # Undo -> succeeds, can_redo becomes True
    res_undo = client.post(f"/api/sessions/{sid}/undo")
    assert res_undo.status_code == 200
    info_after_undo = client.get(f"/api/sessions/{sid}/info").get_json()
    assert info_after_undo["can_undo"] is False
    assert info_after_undo["can_redo"] is True

    # Redo -> succeeds, can_undo becomes True
    res_redo = client.post(f"/api/sessions/{sid}/redo")
    assert res_redo.status_code == 200
    info_after_redo = client.get(f"/api/sessions/{sid}/info").get_json()
    assert info_after_redo["can_undo"] is True
    assert info_after_redo["can_redo"] is False

    # Redo when nothing to redo -> 400
    assert client.post(f"/api/sessions/{sid}/redo").status_code == 400


def test_session_idle_ttl_cleanup(tmp_path):
    app = create_app(sessions_root=str(tmp_path / "ttl_root"), session_ttl_seconds=60.0)
    mgr = app.extensions["session_manager"]
    with app.test_client() as c:
        res = c.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(_pdf_bytes("TTL Test")), "ttl.pdf")},
            content_type="multipart/form-data",
        )
        assert res.status_code == 200
        sid = res.get_json()["session_id"]

        # Create an extra snapshot revision on disk
        c.post(f"/api/sessions/{sid}/pages/rotate", json={"page_index": 0, "angle": 90})
        sess = mgr.sessions[sid]
        assert any(f.startswith("rev_") for f in os.listdir(sess.work_dir))

        # Advance clock past TTL -> evicts in-memory session and removes rev_* snapshots
        evicted = mgr.cleanup_expired(now=sess.last_accessed + 120.0)
        assert evicted == [sid]
        assert sid not in mgr.sessions
        remaining = set(os.listdir(sess.work_dir))
        assert "latest.pdf" in remaining
        assert not any(f.startswith("rev_") for f in remaining)

        # Persisted project can still be lazily reopened afterward
        info = c.get(f"/api/sessions/{sid}/info")
        assert info.status_code == 200


def test_per_session_lock_concurrent_edits(tmp_path):
    app = create_app(sessions_root=str(tmp_path / "lock_root"))
    mgr = app.extensions["session_manager"]
    with app.test_client() as c:
        res = c.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(_pdf_bytes("Concurrent")), "lock.pdf")},
            content_type="multipart/form-data",
        )
        sid = res.get_json()["session_id"]

    def do_rotate(_idx):
        with app.test_client() as tc:
            return tc.post(
                f"/api/sessions/{sid}/pages/rotate",
                json={"page_index": 0, "angle": 90},
            ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(do_rotate, range(6)))

    assert all(code == 200 for code in statuses)
    sess = mgr.sessions[sid]
    assert len(sess.snapshots) == 7  # 1 initial + 6 edits
    assert sess.cursor == 6


def test_500_errors_are_sanitized_and_invalid_images_rejected(client, monkeypatch):
    res = client.post(
        "/api/sessions/upload",
        data={"file": (io.BytesIO(_pdf_bytes("Errors")), "err.pdf")},
        content_type="multipart/form-data",
    )
    sid = res.get_json()["session_id"]

    # Invalid image bytes rejected with 400
    res_img = client.post(
        f"/api/sessions/{sid}/images/add",
        json={"page_index": 0, "bbox": [10, 10, 50, 50], "image_b64": "bm90LWFuLWltYWdl"},
    )
    assert res_img.status_code == 400
    assert "valid image" in res_img.get_json()["error"]

    # Simulated internal crash must NOT leak raw exception / path details
    from app import pdf_editor_engine

    def boom(*_args, **_kwargs):
        raise RuntimeError("secret internal path /etc/shadow leaked")

    monkeypatch.setattr(pdf_editor_engine, "rotate_page", boom)
    res_500 = client.post(
        f"/api/sessions/{sid}/pages/rotate",
        json={"page_index": 0, "angle": 90},
    )
    assert res_500.status_code == 500
    err_msg = res_500.get_json()["error"]
    assert "secret internal path" not in err_msg
    assert err_msg == "An internal server error occurred."


def test_concurrent_lazy_reopen_and_mixed_reads_writes(tmp_path):
    app = create_app(sessions_root=str(tmp_path / "reopen_root"))
    mgr = app.extensions["session_manager"]
    with app.test_client() as c:
        res = c.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(_pdf_bytes("Reopen Lock")), "reopen.pdf")},
            content_type="multipart/form-data",
        )
        assert res.status_code == 200
        sid = res.get_json()["session_id"]

    # Simulate restart/eviction while persisted latest.pdf exists on disk
    mgr.sessions.clear()

    def do_rotate(_idx):
        with app.test_client() as tc:
            return tc.post(
                f"/api/sessions/{sid}/pages/rotate",
                json={"page_index": 0, "delta_deg": 90},
            ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(do_rotate, range(4)))

    assert statuses == [200, 200, 200, 200]
    sess = mgr.sessions[sid]
    assert len(sess.snapshots) == 5  # 1 reopened + 4 concurrent edits
    assert sess.cursor == 4

    # Interleave concurrent renders, inspections, downloads, and edits
    def worker(i):
        with app.test_client() as tc:
            if i % 3 == 0:
                return tc.post(f"/api/sessions/{sid}/pages/rotate", json={"page_index": 0, "delta_deg": 90}).status_code
            if i % 3 == 1:
                return tc.get(f"/api/sessions/{sid}/pages/0/render?zoom=0.5").status_code
            return tc.get(f"/api/sessions/{sid}/download").status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        mixed_statuses = list(pool.map(worker, range(9)))
    assert all(code == 200 for code in mixed_statuses)


def test_error_sanitization_missing_fields_and_sync_warning(tmp_path, caplog, monkeypatch):
    app = create_app(sessions_root=str(tmp_path / "err_root"))
    app.config["TESTING"] = True
    client = app.test_client()

    # Corrupt PDF bytes that pass %PDF- header check must not leak temp snapshot paths
    with caplog.at_level("WARNING"):
        res_corrupt = client.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(b"%PDF-1.4\n%%EOF\ngarbage"), "corrupt.pdf")},
            content_type="multipart/form-data",
        )
    assert res_corrupt.status_code == 400
    msg = res_corrupt.get_json()["error"]
    assert "rev_" not in msg
    assert str(tmp_path) not in msg
    assert "Could not open PDF file" in msg

    res_up = client.post(
        "/api/sessions/upload",
        data={"file": (io.BytesIO(_pdf_bytes("Safe Errors")), "safe.pdf")},
        content_type="multipart/form-data",
    )
    sid = res_up.get_json()["session_id"]

    # Missing required JSON key returns 400 with clean field message (not 404)
    res_missing_key = client.post(f"/api/sessions/{sid}/pages/rotate", json={})
    assert res_missing_key.status_code == 400
    assert res_missing_key.get_json()["error"] == "Missing required field: page_index"

    # Raw stream syntax error returns 400 cleanly without leaking parser details
    import pikepdf

    monkeypatch.setattr(
        pikepdf,
        "parse_content_stream",
        lambda *_a, **_kw: (_ for _ in ()).throw(pikepdf.PdfError("bad token in C:\\temp\\stream")),
    )
    res_stream = client.post(f"/api/sessions/{sid}/pages/0/stream", json={"stream": "bad stream"})
    assert res_stream.status_code == 400
    assert res_stream.get_json()["error"] == "Invalid PDF content stream syntax."
    monkeypatch.undo()

    # ValueError containing an internal file path is sanitized before reaching browser
    from app import pdf_editor_engine

    def leaky_value_error(*_args, **_kwargs):
        raise ValueError(r"Bad input at C:\Users\internal\secret\rev_0123456789.pdf")

    monkeypatch.setattr(pdf_editor_engine, "rotate_page", leaky_value_error)
    res_leaky = client.post(f"/api/sessions/{sid}/pages/rotate", json={"page_index": 0})
    assert res_leaky.status_code == 400
    assert res_leaky.get_json()["error"] == "Invalid request input."
    monkeypatch.undo()

    # ProjectStore sync failures are logged with traceback and surfaced via sync_warning
    store = app.extensions["project_store"]
    monkeypatch.setattr(store, "upsert_project", lambda **_kw: (_ for _ in ()).throw(OSError("disk full")))
    with caplog.at_level("ERROR"):
        res_sync = client.post(f"/api/sessions/{sid}/pages/rotate", json={"page_index": 0, "delta_deg": 90})
    assert res_sync.status_code == 200
    assert "sync_warning" in res_sync.get_json()
    assert any("Failed to sync project store" in rec.message for rec in caplog.records)


def test_single_worker_restart_persists_latest_pdf_only(tmp_path):
    root = str(tmp_path / "restart_root")
    app1 = create_app(sessions_root=root)
    with app1.test_client() as c1:
        res_up = c1.post(
            "/api/sessions/upload",
            data={"file": (io.BytesIO(_pdf_bytes("Restart Test")), "restart.pdf")},
            content_type="multipart/form-data",
        )
        sid = res_up.get_json()["session_id"]
        res_ed = c1.post(f"/api/sessions/{sid}/pages/rotate", json={"page_index": 0, "delta_deg": 90})
        assert res_ed.status_code == 200
        assert res_ed.get_json()["doc"]["can_undo"] is True

    # New app instance simulating a server restart: latest PDF persists, undo history does not
    app2 = create_app(sessions_root=root)
    with app2.test_client() as c2:
        reopened = c2.post(f"/api/projects/{sid}/open", json={"page_index": 0})
        assert reopened.status_code == 200
        doc = reopened.get_json()
        assert doc["pages"][0]["rotation"] == 90
        assert doc["can_undo"] is False
        assert doc["history_count"] == 1
