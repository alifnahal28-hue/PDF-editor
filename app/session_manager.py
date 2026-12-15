"""Session lifecycle management, per-session locking, Undo/Redo snapshots, and idle TTL cleanup.

Architecture note:
    Active `PdfSession` objects and `rev_*.pdf` undo/redo snapshot stacks are held in-memory
    per worker process and guarded by per-session `threading.RLock` instances. Because only
    `latest.pdf` and `thumb.png` are persisted to `ProjectStore`, undo/redo history does not
    survive server restarts or TTL eviction (`OMNIPDF_SESSION_TTL`). Scaling beyond a single
    worker process requires moving session state and locks to a shared store such as Redis or
    a database backed by shared object storage.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import pymupdf

from app import pdf_inspector
from app.projects_store import ProjectStore

logger = logging.getLogger(__name__)
DEFAULT_SESSION_TTL_SECONDS = 3600.0  # 1 hour


@dataclass
class PdfSession:
    """Tracks in-memory snapshot history and disk workspace for an open PDF session."""

    session_id: str
    filename: str
    work_dir: str
    snapshots: list[str] = field(default_factory=list)
    cursor: int = -1
    labels: list[str] = field(default_factory=list)
    last_accessed: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    def touch(self, now: float | None = None) -> None:
        with self.lock:
            self.last_accessed = time.time() if now is None else now

    @property
    def current_pdf(self) -> str:
        with self.lock:
            return self.snapshots[self.cursor]

    def push_snapshot(self, path: str, label: str = "Edit") -> None:
        with self.lock:
            self.touch()
            # Discard redo branch
            for old in self.snapshots[self.cursor + 1 :]:
                if os.path.exists(old):
                    try:
                        os.remove(old)
                    except OSError:
                        pass
            self.snapshots = self.snapshots[: self.cursor + 1]
            self.labels = self.labels[: self.cursor + 1]

            # Keep up to 40 history states per session to bound disk usage
            if len(self.snapshots) >= 40:
                dropped = self.snapshots.pop(0)
                self.labels.pop(0)
                if os.path.exists(dropped):
                    try:
                        os.remove(dropped)
                    except OSError:
                        pass
                self.cursor -= 1

            self.snapshots.append(path)
            self.labels.append(label)
            self.cursor = len(self.snapshots) - 1

    def next_snapshot_path(self) -> str:
        return os.path.join(self.work_dir, f"rev_{uuid.uuid4().hex[:10]}.pdf")

    def can_undo(self) -> bool:
        with self.lock:
            return self.cursor > 0

    def can_redo(self) -> bool:
        with self.lock:
            return 0 <= self.cursor < len(self.snapshots) - 1

    def undo(self) -> bool:
        with self.lock:
            self.touch()
            if not self.can_undo():
                return False
            self.cursor -= 1
            return True

    def redo(self) -> bool:
        with self.lock:
            self.touch()
            if not self.can_redo():
                return False
            self.cursor += 1
            return True

    def cleanup_snapshots(self) -> None:
        """Delete transient revision/temp PDF files while preserving persisted project files."""
        preserve = {"latest.pdf", "thumb.png"}
        with self.lock:
            if not os.path.isdir(self.work_dir):
                return
            has_persisted = os.path.isfile(os.path.join(self.work_dir, "latest.pdf"))
            if not has_persisted:
                shutil.rmtree(self.work_dir, ignore_errors=True)
                return
            for entry in os.listdir(self.work_dir):
                if entry in preserve:
                    continue
                target = os.path.join(self.work_dir, entry)
                try:
                    if os.path.isdir(target):
                        shutil.rmtree(target, ignore_errors=True)
                    else:
                        os.remove(target)
                except OSError:
                    pass

    @property
    def revision(self) -> str:
        with self.lock:
            return f"{self.cursor}_{os.path.splitext(os.path.basename(self.current_pdf))[0]}"

    def state_dict(self) -> dict[str, Any]:
        with self.lock:
            info = dict(pdf_inspector.inspect_document(self.current_pdf, include_xobjects=False))
            info["session_id"] = self.session_id
            info["filename"] = self.filename
            info["revision"] = self.revision
            info["can_undo"] = self.can_undo()
            info["can_redo"] = self.can_redo()
            info["history_index"] = self.cursor
            info["history_count"] = len(self.snapshots)
            info["last_action"] = self.labels[self.cursor] if self.cursor >= 0 else ""
            return info


class SessionManager:
    """Manages active PdfSessions, ProjectStore sync, and idle TTL eviction."""

    def __init__(
        self,
        root_dir: str,
        store: ProjectStore,
        idle_ttl_seconds: float | None = None,
    ) -> None:
        self.root_dir = root_dir
        self.store = store
        env_ttl = os.environ.get("OMNIPDF_SESSION_TTL")
        if idle_ttl_seconds is not None:
            self.idle_ttl_seconds = float(idle_ttl_seconds)
        elif env_ttl:
            self.idle_ttl_seconds = float(env_ttl)
        else:
            self.idle_ttl_seconds = DEFAULT_SESSION_TTL_SECONDS
        self.sessions: dict[str, PdfSession] = {}
        self._lock = threading.RLock()

    def sync_store(self, sess: PdfSession, label: str, page_count: int | None = None) -> str | None:
        """Persist latest PDF + thumbnail to ProjectStore; log full errors and return warning text on failure."""
        try:
            self.store.upsert_project(
                project_id=sess.session_id,
                filename=sess.filename,
                pdf_path=sess.current_pdf,
                last_action=label,
                page_count=page_count,
            )
            return None
        except Exception:
            logger.exception("Failed to sync project store for session %s (%s)", sess.session_id, label)
            return "Changes were applied in your current session, but saving to Recent Projects failed."

    def cleanup_expired(self, now: float | None = None) -> list[str]:
        """Evict idle sessions past `idle_ttl_seconds` and delete their transient snapshot files."""
        if self.idle_ttl_seconds <= 0:
            return []
        cutoff = (time.time() if now is None else now) - self.idle_ttl_seconds
        expired: list[PdfSession] = []
        with self._lock:
            for sid, sess in list(self.sessions.items()):
                if sess.last_accessed < cutoff:
                    expired.append(self.sessions.pop(sid))
        for sess in expired:
            sess.cleanup_snapshots()
        return [s.session_id for s in expired]

    def new_session(
        self,
        filename: str,
        builder: Callable[[str], None],
        label: str = "Open",
        sid: str | None = None,
    ) -> PdfSession:
        self.cleanup_expired()
        sid = ProjectStore.validate_id(sid) if sid else uuid.uuid4().hex[:12]
        sdir = os.path.join(self.root_dir, sid)
        existed = os.path.isdir(sdir)
        os.makedirs(sdir, exist_ok=True)
        sess = PdfSession(session_id=sid, filename=filename, work_dir=sdir)
        first_path = sess.next_snapshot_path()
        try:
            builder(first_path)
            with pymupdf.open(first_path) as doc:
                if doc.needs_pass:
                    raise ValueError("Password-protected PDFs are not supported")
                if len(doc) < 1:
                    raise ValueError("PDF has no pages")
            sess.push_snapshot(first_path, label=label)
            with self._lock:
                self.sessions[sid] = sess
            sess.last_sync_warning = self.sync_store(sess, label)  # type: ignore[attr-defined]
            return sess
        except Exception:
            if not existed:
                shutil.rmtree(sdir, ignore_errors=True)
            raise

    def get_session(self, sid: str) -> PdfSession:
        ProjectStore.validate_id(sid)
        self.cleanup_expired()
        with self._lock:
            sess = self.sessions.get(sid)
            if sess:
                sess.touch()
                return sess
            # Lazily reopen persisted project if server restarted or session expired
            latest_pdf, _, fname = self.store.get_project_paths(sid)
            return self.new_session(
                fname,
                lambda dst: shutil.copyfile(latest_pdf, dst),
                label="Reopened",
                sid=sid,
            )

    def remove_session(self, sid: str) -> None:
        with self._lock:
            sess = self.sessions.pop(sid, None)
        if sess is not None:
            sess.cleanup_snapshots()

    def rename_session(self, sid: str, filename: str) -> None:
        with self._lock:
            sess = self.sessions.get(sid)
        if sess is not None:
            with sess.lock:
                sess.filename = filename

    def active_page_data(self, sess: PdfSession, pidx_hint: int | None = None) -> dict[str, Any]:
        with sess.lock:
            doc_state = sess.state_dict()
            pcount = max(1, int(doc_state.get("page_count", 1)))
            idx = max(0, min(pcount - 1, int(pidx_hint if pidx_hint is not None else 0)))
            return pdf_inspector.inspect_page(sess.current_pdf, idx)
