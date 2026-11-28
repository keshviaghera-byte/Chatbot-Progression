"""Shared helpers for upload and download routes."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import Request
from fastapi.responses import FileResponse

from app.core.errors import AppError
from app.documents.storage import Storage


def storage_of(request: Request) -> Storage:
    return request.app.state.storage


def wake_ingestion(request: Request) -> None:
    """Tell the in-process job runner there is new work (no-op until it exists)."""
    event = getattr(request.app.state, "ingest_wakeup", None)
    if event is not None:
        event.set()


def download_response(storage: Storage, storage_key: str, filename: str, media_type: str) -> FileResponse:
    """Serve an original file safely (S17): always as a download, never rendered in our origin."""
    path = storage.path(storage_key)
    if not path.is_file():
        raise AppError("not_found", "The stored file is missing.", status_code=404)
    ascii_name = filename.encode("ascii", "replace").decode().replace('"', "'").replace("?", "_")
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Content-Disposition": disposition,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "private, no-store",
        },
    )
