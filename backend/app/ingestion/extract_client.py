"""Run the sandboxed extractor subprocess (docs/v2-architecture.md §7.2, S3).

- `asyncio.create_subprocess_exec`, so the event loop (chat, heartbeat) keeps running;
- an EMPTY environment (only PATH and a no-bytecode flag), a new process group, no inherited files;
- the file goes in on stdin, JSON comes back on stdout, read up to a byte cap;
- a wall-clock timeout kills the whole process group.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
from pathlib import Path

import anyio

from app.core.logging import get_logger

log = get_logger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[2]  # the folder containing the `app` package


class ExtractionError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def extract_file(
    path: Path,
    *,
    kind: str,
    max_pages: int,
    max_chars: int,
    memory_mb: int,
    timeout_s: float,
) -> list[dict]:
    data = await anyio.Path(path).read_bytes()
    cmd = [
        sys.executable,
        "-m",
        "app.documents.extract",
        "--kind",
        kind,
        "--max-pages",
        str(max_pages),
        "--max-chars",
        str(max_chars),
        "--memory-mb",
        str(memory_mb),
        "--cpu-s",
        str(max(1, int(timeout_s))),
    ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
        cwd=str(BACKEND_ROOT),
        close_fds=True,
        start_new_session=True,
    )
    cap = max_chars * 4 + 1_000_000  # UTF-8 and JSON escaping overhead
    try:
        out = await asyncio.wait_for(_communicate(proc, data, cap), timeout=timeout_s)
    except TimeoutError:
        _kill(proc)
        raise ExtractionError("extraction_timeout") from None
    except _OutputTooLarge:
        _kill(proc)
        raise ExtractionError("too_much_content") from None
    finally:
        with contextlib.suppress(ProcessLookupError):
            if proc.returncode is None:
                _kill(proc)
        with contextlib.suppress(Exception):
            await proc.wait()
    try:
        result = json.loads(out.decode("utf-8")) if out else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        result = {}
    if "error" in result:
        raise ExtractionError(str(result["error"]))
    pages = result.get("pages")
    if not isinstance(pages, list):
        # Crashed (signal, memory limit) without a result.
        log.warning("ingest.extractor_crashed", returncode=proc.returncode)
        raise ExtractionError("extraction_failed")
    return pages


class _OutputTooLarge(Exception):
    pass


async def _communicate(proc: asyncio.subprocess.Process, data: bytes, cap: int) -> bytes:
    assert proc.stdin and proc.stdout
    proc.stdin.write(data)
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        await proc.stdin.drain()
    proc.stdin.close()
    chunks, size = [], 0
    while True:
        block = await proc.stdout.read(65536)
        if not block:
            break
        size += len(block)
        if size > cap:
            raise _OutputTooLarge
        chunks.append(block)
    await proc.wait()
    return b"".join(chunks)


def _kill(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
