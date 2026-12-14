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
