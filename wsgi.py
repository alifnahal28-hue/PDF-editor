"""WSGI entrypoint for production deployments (Gunicorn / Waitress)."""

from __future__ import annotations

from app.server import create_app

app = create_app()
