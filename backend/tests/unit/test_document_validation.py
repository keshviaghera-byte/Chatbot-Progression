"""File-type detection and filename cleaning (docs/v2-architecture.md §6.2, S3–S5)."""

from __future__ import annotations

import codecs

import pytest

from app.core.errors import AppError
from app.documents.validation import clean_filename, detect_text_encoding, sniff, title_from_filename


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\x\\invoice.pdf", "invoice.pdf"),
        ("inv\u202eoice\x07.pdf", "invoice.pdf"),  # bidi override and a control character
        ("  spaced   out  name .pdf ", "spaced out name .pdf"),
        ("CON.txt", "_CON.txt"),
        ("", "document.txt"),
        ("....", "document.txt"),
        ("Ｆｕｌｌｗｉｄｔｈ.pdf", "Ｆｕｌｌｗｉｄｔｈ.pdf"),
    ],
)
def test_clean_filename(raw: str, expected: str) -> None:
    assert clean_filename(raw) == expected


def test_long_filenames_keep_their_extension() -> None:
    cleaned = clean_filename("a" * 400 + ".pdf")
    assert len(cleaned) == 200 and cleaned.endswith(".pdf")


def test_title_from_filename() -> None:
    assert title_from_filename("refund_policy-v3.pdf") == "Refund policy v3"
    assert title_from_filename("FAQ.md") == "FAQ"


def test_sniff_requires_content_and_extension_to_agree() -> None:
    assert sniff(b"%PDF-1.7", "a.pdf", lambda: b"").media_type == "application/pdf"
    assert sniff(b"hello", "a.md", lambda: b"hello").media_type == "text/markdown"
    for head, name in [(b"MZ..", "a.pdf"), (b"%PDF-1.7", "a.txt"), (b"hi", "a.exe"), (b"hi", "a.PDF.exe")]:
        with pytest.raises(AppError):
            sniff(head, name, lambda h=head: h)


def test_text_encodings() -> None:
    assert detect_text_encoding(b"ok") == "utf-8-sig"
    assert detect_text_encoding(codecs.BOM_UTF8 + b"ok") == "utf-8-sig"
    assert detect_text_encoding("ok".encode("utf-16")) == "utf-16"
    with pytest.raises(AppError) as bad:
        detect_text_encoding("café".encode("latin-1"))
    assert bad.value.code == "unsupported_encoding"
    with pytest.raises(AppError) as binary:
        detect_text_encoding(b"a\x00b")
    assert binary.value.code == "unsupported_file_type"
