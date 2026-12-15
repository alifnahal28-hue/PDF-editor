"""Persistent recent PDF projects library with pre-rendered thumbnails for instant Start Menu loading."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from datetime import datetime, timezone
from typing import Any

import pymupdf

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_UNSAFE_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


class ProjectNotFoundError(KeyError):
    """Raised when a persisted project or its assets do not exist."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "Project not found"


class ProjectStore:
    """Persists worked-on PDF projects and page-1 thumbnails under `root_dir`."""

    @staticmethod
    def sanitize_filename(filename: str, default: str = "document.pdf") -> str:
        """Strip paths, control/unsafe characters, and enforce a safe `.pdf` filename."""
        raw = str(filename or "").replace("\\", "/")
        base = os.path.basename(raw).strip()
        base = _UNSAFE_FILENAME_RE.sub("_", base).lstrip(".").strip()
        if not base or base in (".", ".."):
            base = default
        stem, ext = os.path.splitext(base)
        stem = stem[:120].strip(" .") or os.path.splitext(default)[0]
        if ext.lower() != ".pdf":
            return f"{stem}{ext}.pdf" if ext else f"{stem}.pdf"
        return f"{stem}.pdf"

    @staticmethod
    def validate_id(project_id: str) -> str:
        if not project_id or not _SAFE_ID_RE.fullmatch(project_id):
            raise ValueError(f"Invalid project id: {project_id!r}")
        return project_id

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
        tmp = f"{self.index_path}.{os.getpid()}.{threading.get_ident()}.tmp"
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
        self.validate_id(project_id)
        safe_name = self.sanitize_filename(filename)
        pdir = os.path.join(self.root_dir, project_id)
        latest_pdf = os.path.join(pdir, "latest.pdf")
        thumb_path = os.path.join(pdir, "thumb.png")

        with self._lock:
            os.makedirs(pdir, exist_ok=True)
            if os.path.abspath(pdf_path) != os.path.abspath(latest_pdf):
                shutil.copyfile(pdf_path, latest_pdf)

            rendered_count = self._render_cover_thumb(latest_pdf, thumb_path)
            count = page_count if page_count is not None else rendered_count
            file_size = os.path.getsize(latest_pdf) if os.path.isfile(latest_pdf) else 0
            now_ts = time.time()
            now_iso = datetime.now(timezone.utc).isoformat()

            entry = {
                "project_id": project_id,
                "filename": safe_name,
                "page_count": int(count),
                "file_size": int(file_size),
                "last_action": last_action,
                "updated_at": now_iso,
                "updated_ts": now_ts,
            }

            items = [it for it in self._read_index() if it.get("project_id") != project_id]
            items.insert(0, entry)
            # Keep recent 50 projects in index
            self._write_index(items[:50])
            return entry

    def rename_project(self, project_id: str, new_filename: str) -> dict[str, Any]:
        self.validate_id(project_id)
        clean = self.sanitize_filename(new_filename)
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
                raise ProjectNotFoundError(f"Unknown project {project_id}")
            self._write_index(items)
            return target

    def delete_project(self, project_id: str) -> None:
        self.validate_id(project_id)
        with self._lock:
            items = [it for it in self._read_index() if it.get("project_id") != project_id]
            self._write_index(items)
            pdir = os.path.join(self.root_dir, project_id)
            if os.path.isdir(pdir):
                shutil.rmtree(pdir, ignore_errors=True)

    def get_project_paths(self, project_id: str) -> tuple[str, str, str]:
        """Return (latest_pdf_path, thumb_path, filename) or raise ProjectNotFoundError."""
        self.validate_id(project_id)
        pdir = os.path.join(self.root_dir, project_id)
        latest_pdf = os.path.join(pdir, "latest.pdf")
        thumb_path = os.path.join(pdir, "thumb.png")
        with self._lock:
            if not os.path.isfile(latest_pdf):
                raise ProjectNotFoundError(f"Project {project_id} not found")
            filename = "document.pdf"
            for it in self._read_index():
                if it.get("project_id") == project_id:
                    filename = it.get("filename", filename)
                    break
            return latest_pdf, thumb_path, filename
