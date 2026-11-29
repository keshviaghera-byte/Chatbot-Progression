"""Clean extracted text without destroying meaning (docs/v2-architecture.md §7.2, roadmap §12.5)."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

CLEANER_VERSION = "v2"  # v2: typographic ligatures expanded (part of the index config, so it re-indexes)

_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")
# PDF text often keeps ligatures ("ﬁ" for "fi"), which breaks keyword search and embeddings. NFKC would
# expand them but also rewrites other characters, so only the Latin ligature block is mapped.
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"})
_DIGITS = re.compile(r"\d+")
_LOW_QUALITY_RATIO = 0.05


@dataclass
class CleanedPage:
    page: int | None
    text: str


@dataclass
class CleanResult:
    pages: list[CleanedPage]
    warnings: dict = field(default_factory=dict)


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text).translate(_LIGATURES).replace("\r\n", "\n").replace("\r", "\n")
    # Drop control characters except newline and tab; keep everything printable.
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    text = _HYPHEN_BREAK.sub(lambda m: m.group(1) + m.group(2) if m.group(2).islower() else m.group(0), text)
    lines = [" ".join(line.replace("\t", " ").split()) for line in text.split("\n")]
    out: list[str] = []
    for line in lines:  # at most one blank line in a row
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _signature(line: str) -> str:
    return _DIGITS.sub("#", line.strip().lower())


def _repeated_edges(pages: list[str]) -> set[str]:
    """Header/footer lines: among the first or last 2 lines of at least half the pages (≥3 pages)."""
    if len(pages) < 3:
        return set()
    counts: Counter[str] = Counter()
    for text in pages:
        lines = [ln for ln in text.split("\n") if ln.strip()]
        edges = {_signature(ln) for ln in lines[:2] + lines[-2:]}
        counts.update(s for s in edges if s and len(s) <= 120)
    return {sig for sig, n in counts.items() if n >= max(2, len(pages) / 2)}


def _quality_is_low(text: str) -> bool:
    if not text:
        return False
    odd = sum(1 for ch in text if ch == "�" or unicodedata.category(ch) in ("Co", "Cn"))
    return odd / len(text) > _LOW_QUALITY_RATIO


def clean_pages(raw: list[dict]) -> CleanResult:
    normalised = [_normalise(p.get("text") or "") for p in raw]
    repeated = _repeated_edges(normalised)
    pages: list[CleanedPage] = []
    for item, text in zip(raw, normalised, strict=True):
        if repeated:
            kept = "\n".join(ln for ln in text.split("\n") if _signature(ln) not in repeated).strip()
            text = kept or text  # never remove a page's only content
        pages.append(CleanedPage(item.get("page"), text))
    warnings: dict = {}
    empty = [p.page for p in pages if not p.text and p.page is not None]
    if empty and len(empty) < len(pages):
        warnings["pages_without_text"] = empty
    if _quality_is_low("".join(p.text for p in pages)):
        warnings["low_text_quality"] = True
    return CleanResult(pages=pages, warnings=warnings)
