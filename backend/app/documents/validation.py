"""File-type detection from content and filename cleaning (docs/v2-architecture.md §6.2, S3–S5).

The type always comes from the bytes. The extension must agree with them, so a renamed executable or an
HTML page called `invoice.pdf` is refused.
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath

from app.core.errors import AppError

ALLOWED_EXTENSIONS = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/markdown"}
FILENAME_MAX = 200
# Bidirectional override/isolate characters (used to disguise "invoice‮fdp.exe" as "invoiceexe.pdf").
_BIDI = dict.fromkeys(map(ord, "‪‫‬‭‮⁦⁧⁨⁩‎‏"))
_WINDOWS_RESERVED = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)


def unsupported_type() -> AppError:
    return AppError(
        "unsupported_file_type",
        "This file type isn't supported. Please upload a PDF, TXT or MD file.",
        status_code=415,
    )


def clean_filename(raw: str | None, extension_fallback: str = ".txt") -> str:
    """Display-only name: never used in a file path (paths are built from IDs)."""
    name = raw or ""
    # Keep only the last path component, whichever separator the client used.
    name = PureWindowsPath(PurePosixPath(name).name).name
    name = unicodedata.normalize("NFC", name).translate(_BIDI)
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C")
    name = " ".join(name.split()).strip(" .")
    if _WINDOWS_RESERVED.match(name):
        name = f"_{name}"
    if len(name) > FILENAME_MAX:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 10:
            name = stem[: FILENAME_MAX - len(ext) - 1].rstrip() + "." + ext
        else:
            name = name[:FILENAME_MAX]
    return name or f"document{extension_fallback}"


def title_from_filename(filename: str) -> str:
    """'refund_policy-v3.pdf' -> 'Refund policy v3' (admins can edit the title later)."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    words = " ".join(re.sub(r"[_\-]+", " ", stem).split())
    return (words[:1].upper() + words[1:])[:FILENAME_MAX] if words else filename[:FILENAME_MAX]


def extension_of(filename: str) -> str:
    dot = filename.rfind(".")
    return filename[dot:].lower() if dot != -1 else ""


@dataclass(frozen=True)
class Sniffed:
    media_type: str
    encoding: str | None  # text files only


def sniff(head: bytes, filename: str, read_all: callable) -> Sniffed:  # type: ignore[valid-type]
    """Decide the type from the content and check it matches the extension.

    `head` is the first bytes of the file; `read_all()` returns the whole file (only called for text).
    """
    ext = extension_of(filename)
    if ext not in ALLOWED_EXTENSIONS:
        raise unsupported_type()
    if ext == ".pdf":
        if not head.startswith(b"%PDF-"):
            raise unsupported_type()
        return Sniffed("application/pdf", None)
    if head.startswith(b"%PDF-"):
        raise unsupported_type()  # a PDF renamed to .txt/.md
    data = read_all()
    return Sniffed(ALLOWED_EXTENSIONS[ext], detect_text_encoding(data))


def detect_text_encoding(data: bytes) -> str:
    """UTF-8 (BOM optional) or UTF-16 with a BOM. Anything else is refused with a clear message."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            data.decode("utf-16")
        except UnicodeDecodeError:
            raise _bad_encoding() from None
        return "utf-16"
    if b"\x00" in data:
        raise unsupported_type()  # binary content
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _bad_encoding() from None
    return "utf-8-sig"


def _bad_encoding() -> AppError:
    return AppError(
        "unsupported_encoding",
        "This text file isn't UTF-8. Please save it as UTF-8 and upload it again.",
        status_code=415,
    )
