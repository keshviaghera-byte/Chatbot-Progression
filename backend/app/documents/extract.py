"""Text extraction, run as a sandboxed subprocess (docs/v2-architecture.md §7.2, S3).

    python -m app.documents.extract --kind pdf|text --max-pages N --max-chars N --memory-mb N --cpu-s N < file

The parent starts this with an EMPTY environment (no database password, no API key), a new process
group and the file on stdin. The very first thing it does is limit itself (memory, CPU time, open
files, no file writes, no new processes); only then is PyMuPDF imported. A malformed PDF can at worst
crash or hang this process, never the API.

Output (stdout, one JSON object): {"pages": [{"page": 1, "text": "..."}]} or {"error": "<code>"}.
Text files are one logical page with "page": null.
"""

from __future__ import annotations

import argparse
import json
import sys


def _limit_self(memory_mb: int, cpu_s: int) -> None:
    import resource
    import signal

    # Writing a file is forbidden (RLIMIT_FSIZE=0); fail the write instead of being killed by SIGXFSZ.
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    limits = [
        (resource.RLIMIT_AS, memory_mb * 1024 * 1024),
        (resource.RLIMIT_CPU, cpu_s),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NPROC, 0),
    ]
    for res, value in limits:
        try:
            resource.setrlimit(res, (value, value))
        except (ValueError, OSError):
            pass  # e.g. NPROC below the current count for this user; the others still apply


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def _extract_pdf(data: bytes, max_pages: int, max_chars: int) -> dict:
    import pymupdf  # imported only after the limits are in place

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        return {"error": "corrupt_file"}
    if doc.needs_pass:
        return {"error": "encrypted_pdf"}  # needs a user password (owner-only restrictions open fine)
    if doc.page_count == 0:
        return {"error": "corrupt_file"}
    if doc.page_count > max_pages:
        return {"error": "too_many_pages"}
    pages, total = [], 0
    try:
        for index, page in enumerate(doc, start=1):
            text = page.get_text("text", sort=True) or ""
            # Filled form fields (common on invoices). PyMuPDF usually already renders their values
            # into the page text; add a line only when the value is missing there (preflight finding 2).
            extra = []
            for widget in page.widgets() or []:
                value = widget.field_value or ""
                value = value.strip() if isinstance(value, str) else str(value)
                if value and value not in text:
                    label = (widget.field_label or widget.field_name or "Field").strip()
                    extra.append(f"{label}: {value}")
            if extra:
                text = text.rstrip() + "\n" + "\n".join(extra)
            total += len(text)
            if total > max_chars:
                return {"error": "too_much_content"}
            pages.append({"page": index, "text": text})
    except MemoryError:
        return {"error": "extraction_failed"}
    except Exception:
        return {"error": "corrupt_file"}
    return {"pages": pages}


def _extract_text(data: bytes, max_chars: int) -> dict:
    import codecs

    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return {"error": "extraction_failed"}
    if len(text) > max_chars:
        return {"error": "too_much_content"}
    return {"pages": [{"page": None, "text": text}]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=["pdf", "text"], required=True)
    parser.add_argument("--max-pages", type=int, required=True)
    parser.add_argument("--max-chars", type=int, required=True)
    parser.add_argument("--memory-mb", type=int, default=1024)
    parser.add_argument("--cpu-s", type=int, default=60)
    args = parser.parse_args()
    data = sys.stdin.buffer.read()
    _limit_self(args.memory_mb, args.cpu_s)
    try:
        if args.kind == "pdf":
            result = _extract_pdf(data, args.max_pages, args.max_chars)
        else:
            result = _extract_text(data, args.max_chars)
    except MemoryError:
        result = {"error": "extraction_failed"}
    _emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
