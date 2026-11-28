"""Streaming multipart upload (docs/v2-architecture.md §6.1).

FastAPI's `UploadFile` reads the whole body before authentication and limits run, and spools it to /tmp
on another filesystem. Upload routes therefore take the raw `Request`: dependencies (auth, rate limit,
quota pre-check, free space) run first, then the body is streamed through python-multipart's parser
straight into `uploads/tmp`, counting bytes and hashing as it arrives, and stopping at the limit.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Request
from python_multipart.multipart import MultipartParser, parse_options_header

from app.core.errors import AppError

MULTIPART_OVERHEAD = 64 * 1024  # boundaries and part headers on top of the file itself
TEXT_FIELD_MAX = 200


@dataclass
class ReceivedFile:
    path: Path
    filename: str
    size: int
    sha256: bytes
    head: bytes
    fields: dict[str, str] = field(default_factory=dict)


def too_large(limit_bytes: int) -> AppError:
    return AppError(
        "file_too_large",
        f"This file is too large. The limit is {limit_bytes // (1024 * 1024)} MB.",
        status_code=413,
    )


class _TooLarge(Exception):
    pass


async def receive_upload(request: Request, temp_path: Path, *, limit_bytes: int) -> ReceivedFile:
    """Stream exactly one file part (named `file`) to `temp_path`. Small text fields are kept.

    The temp file is removed on any error. The caller owns it afterwards.
    """
    content_type = request.headers.get("content-type", "")
    ctype, params = parse_options_header(content_type)
    boundary = params.get(b"boundary")
    if ctype != b"multipart/form-data" or not boundary:
        raise AppError("validation_error", "Send the file as multipart/form-data.", status_code=422)
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit_bytes + MULTIPART_OVERHEAD:
        raise too_large(limit_bytes)

    sha = hashlib.sha256()
    state: dict = {
        "headers": {},
        "field": b"",
        "value": b"",
        "name": None,
        "filename": None,
        "fh": None,
        "size": 0,
        "head": b"",
        "files": 0,
        "text": bytearray(),
    }
    fields: dict[str, str] = {}
    out = {"filename": None}

    def on_part_begin() -> None:
        state.update(headers={}, name=None, filename=None, text=bytearray())

    def on_header_field(data: bytes, start: int, end: int) -> None:
        state["field"] += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        state["value"] += data[start:end]

    def on_header_end() -> None:
        state["headers"][state["field"].lower()] = state["value"]
        state["field"], state["value"] = b"", b""

    def on_headers_finished() -> None:
        _, disp = parse_options_header(state["headers"].get(b"content-disposition", b""))
        name = disp.get(b"name", b"").decode("utf-8", "replace")
        state["name"] = name
        if name == "file" and b"filename" in disp:
            state["files"] += 1
            if state["files"] > 1:
                raise AppError("validation_error", "Upload one file at a time.", status_code=422)
            out["filename"] = disp[b"filename"].decode("utf-8", "replace")
            state["fh"] = open(temp_path, "wb")  # noqa: SIM115 - closed in on_part_end / finally

    def on_part_data(data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if state["fh"] is not None:
            state["size"] += len(chunk)
            if state["size"] > limit_bytes:
                raise _TooLarge
            if len(state["head"]) < 16:
                state["head"] += chunk[: 16 - len(state["head"])]
            sha.update(chunk)
            state["fh"].write(chunk)
        elif len(state["text"]) < TEXT_FIELD_MAX:
            state["text"] += chunk[: TEXT_FIELD_MAX - len(state["text"])]

    def on_part_end() -> None:
        if state["fh"] is not None:
            state["fh"].close()
            state["fh"] = None
        elif state["name"]:
            fields[state["name"]] = bytes(state["text"]).decode("utf-8", "replace").strip()

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
        },
    )
    try:
        async for chunk in request.stream():
            parser.write(chunk)
        parser.finalize()
    except _TooLarge:
        _cleanup(state, temp_path)
        raise too_large(limit_bytes) from None
    except AppError:
        _cleanup(state, temp_path)
        raise
    except Exception:  # malformed multipart, client disconnect mid-upload, ...
        _cleanup(state, temp_path)
        raise AppError(
            "validation_error", "The upload was incomplete or malformed.", status_code=400
        ) from None
    if out["filename"] is None:
        _cleanup(state, temp_path)
        raise AppError(
            "validation_error", "No file was sent (expected a part named 'file').", status_code=422
        )
    return ReceivedFile(
        path=temp_path,
        filename=out["filename"],
        size=state["size"],
        sha256=sha.digest(),
        head=state["head"],
        fields=fields,
    )


def _cleanup(state: dict, temp_path: Path) -> None:
    if state.get("fh") is not None:
        state["fh"].close()
        state["fh"] = None
    temp_path.unlink(missing_ok=True)
