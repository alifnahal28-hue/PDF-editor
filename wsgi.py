"""WSGI entrypoint for production deployments (Gunicorn / Waitress).

Deploy with a single worker process and multiple threads (`--workers 1 --threads 4`):
active sessions and undo/redo history are stored in-memory per process, while only the
latest PDF persists across restarts. Scaling to multiple workers requires migrating
sessions and locks to Redis or a database with shared file storage (see README.md).
"""

from __future__ import annotations

from app.server import create_app

app = create_app()
