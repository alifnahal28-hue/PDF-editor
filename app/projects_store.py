"""Persistent recent PDF projects library with pre-rendered thumbnails for instant Start Menu loading."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from typing import Any

import pymupdf


class ProjectStore:
    """Persists worked-on PDF projects and page-1 thumbnails under `root_dir`."""

    def __init__(self, root_dir: str) -> None:
        self.root_dir = root_dir
        os.makedirs(self.root_dir, exist_ok=True)
        self.index_path = os.path.join(self.root_dir, "projects_index.json")
        self._lock = threading.Lock()

    def _read_index(self) -> list[dict[str, Any]]:
        if not os.path.isfile(self.index_path):
            return []
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return []

    def _write_index(self, items: list[dict[str, Any]]) -> None:
        tmp = self.index_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2)
        os.replace(tmp, self.index_path)

    @staticmethod
    def _render_cover_thumb(pdf_path: str, thumb_path: str) -> int:
        """Render page 0 thumbnail quickly and return page count."""
        with pymupdf.open(pdf_path) as doc:
            count = len(doc)
            if count > 0:
                page = doc[0]
                scale = min(0.65, 320.0 / max(100.0, float(page.rect.width)))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
                pix.save(thumb_path)
            return count

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            items = self._read_index()
            valid: list[dict[str, Any]] = []
            changed = False
            for rec in items:
                pid = rec.get("project_id", "")
                pdir = os.path.join(self.root_dir, pid)
                latest_pdf = os.path.join(pdir, "latest.pdf")
                if pid and os.path.isfile(latest_pdf):
                    valid.append(rec)
                else:
                    changed = True
            if changed:
                self._write_index(valid)
            valid.sort(key=lambda r: float(r.get("updated_ts", 0.0)), reverse=True)
            return valid

    def upsert_project(
        self,
        project_id: str,
        filename: str,
        pdf_path: str,
        last_action: str = "Edited",
        page_count: int | None = None,
    ) -> dict[str, Any]:
        pdir = os.path.join(self.root_dir, project_id)
        os.makedirs(pdir, exist_ok=True)
        latest_pdf = os.path.join(pdir, "latest.pdf")
        thumb_path = os.path.join(pdir, "thumb.png")

        if os.path.abspath(pdf_path) != os.path.abspath(latest_pdf):
            shutil.copyfile(pdf_path, latest_pdf)

        rendered_count = self._render_cover_thumb(latest_pdf, thumb_path)
        count = page_count if page_count is not None else rendered_count
        file_size = os.path.getsize(latest_pdf) if os.path.isfile(latest_pdf) else 0
        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()

        entry = {
            "project_id": project_id,
            "filename": filename,
            "page_count": int(count),
            "file_size": int(file_size),
            "last_action": last_action,
            "updated_at": now_iso,
            "updated_ts": now_ts,
        }

        with self._lock:
            items = [it for it in self._read_index() if it.get("project_id") != project_id]
            items.insert(0, entry)
            # Keep recent 50 projects in index
            self._write_index(items[:50])
        return entry

    def rename_project(self, project_id: str, new_filename: str) -> dict[str, Any]:
        clean = os.path.basename(new_filename.strip()) or "document.pdf"
        if not clean.lower().endswith(".pdf"):
            clean += ".pdf"
        with self._lock:
            items = self._read_index()
            target = None
            for it in items:
                if it.get("project_id") == project_id:
                    it["filename"] = clean
                    it["updated_ts"] = time.time()
                    it["updated_at"] = datetime.now(timezone.utc).isoformat()
                    target = it
                    break
            if target is None:
                raise KeyError(f"Unknown project {project_id}")
            self._write_index(items)
            return target

    def delete_project(self, project_id: str) -> None:
        with self._lock:
            items = [it for it in self._read_index() if it.get("project_id") != project_id]
            self._write_index(items)
        pdir = os.path.join(self.root_dir, project_id)
        if os.path.isdir(pdir):
            shutil.rmtree(pdir, ignore_errors=True)

    def get_project_paths(self, project_id: str) -> tuple[str, str, str]:
        """Return (latest_pdf_path, thumb_path, filename) or raise KeyError."""
        pdir = os.path.join(self.root_dir, project_id)
        latest_pdf = os.path.join(pdir, "latest.pdf")
        thumb_path = os.path.join(pdir, "thumb.png")
        if not os.path.isfile(latest_pdf):
            raise KeyError(f"Project {project_id} not found")
        filename = "document.pdf"
        with self._lock:
            for it in self._read_index():
                if it.get("project_id") == project_id:
                    filename = it.get("filename", filename)
                    break
        return latest_pdf, thumb_path, filename
