"""Structure-aware chunking (docs/v2-architecture.md §7.2, roadmap §12.1).

1. Split each page into blocks: Markdown headings, heading-like short lines, paragraphs.
2. Pack whole blocks into chunks of about `target` tokens, with `overlap` tokens carried over from the
   end of the previous chunk, never above `max_tokens` (bge reads at most 512).
3. A heading never ends a chunk; each chunk records its current heading and its page range.
4. A block larger than the cap is split by sentences, then by words.

Token counts come from the embedding model's own tokenizer (`count`).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

CHUNKER_VERSION = "v1"

_MD_HEADING = re.compile(r"^#{1,6}\s+(.*)$")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_ENDS_SENTENCE = re.compile(r"[.!?:;,]$")


@dataclass
class Block:
    text: str
    page: int | None
    is_heading: bool = False


@dataclass
class Chunk:
    ordinal: int
    text: str
    heading: str | None
    page_start: int | None
    page_end: int | None
    token_count: int


def _looks_like_heading(line: str, next_line: str | None) -> bool:
    words = line.split()
    return (
        0 < len(words) <= 10
        and len(line) <= 80
        and not _ENDS_SENTENCE.search(line)
        and next_line is not None
        and len(next_line) > len(line)
        and (line[0].isupper() or line[0].isdigit())
    )


def split_blocks(pages: list[tuple[int | None, str]]) -> list[Block]:
    blocks: list[Block] = []
    for page, text in pages:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for para in paragraphs:
            lines = para.split("\n")
            buffer: list[str] = []
            for i, line in enumerate(lines):
                md = _MD_HEADING.match(line)
                nxt = lines[i + 1] if i + 1 < len(lines) else None
                if md or (not buffer and _looks_like_heading(line, nxt)):
                    if buffer:
                        blocks.append(Block(" ".join(buffer), page))
                        buffer = []
                    blocks.append(Block((md.group(1) if md else line).strip(), page, is_heading=True))
                else:
                    buffer.append(line)
            if buffer:
                blocks.append(Block(" ".join(buffer), page))
    return blocks


def _split_oversized(block: Block, max_tokens: int, count: Callable[[str], int]) -> list[Block]:
    if count(block.text) <= max_tokens:
        return [block]
    pieces: list[str] = []
    current = ""
    for sentence in _SENTENCE.split(block.text):
        candidate = f"{current} {sentence}".strip()
        if count(candidate) <= max_tokens:
            current = candidate
            continue
        if current:
            pieces.append(current)
        if count(sentence) <= max_tokens:
            current = sentence
            continue
        # A single sentence longer than the cap: split by words.
        words, current = sentence.split(), ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if count(candidate) > max_tokens and current:
                pieces.append(current)
                current = word
            else:
                current = candidate
    if current:
        pieces.append(current)
    return [Block(p, block.page) for p in pieces]


def _tail(text: str, overlap: int, count: Callable[[str], int]) -> str:
    """The last ~`overlap` tokens of `text`, cut at a word boundary."""
    if overlap <= 0:
        return ""
    words = text.split()
    tail: list[str] = []
    for word in reversed(words):
        tail.insert(0, word)
        if count(" ".join(tail)) >= overlap:
            break
    return " ".join(tail) if len(tail) < len(words) else ""


def chunk_pages(
    pages: list[tuple[int | None, str]],
    *,
    count: Callable[[str], int],
    target: int = 350,
    overlap: int = 50,
    max_tokens: int = 480,
) -> list[Chunk]:
    blocks: list[Block] = []
    for block in split_blocks(pages):
        # Leave room for the overlap carried into the next chunk (otherwise it could never fit).
        piece_cap = max(16, max_tokens - overlap)
        blocks.extend([block] if block.is_heading else _split_oversized(block, piece_cap, count))

    chunks: list[Chunk] = []
    heading: str | None = None
    parts: list[Block] = []
    carry = ""

    def flush() -> None:
        nonlocal parts, carry
        body = [b for b in parts if b.text]
        if not body or all(b.is_heading for b in body):
            return
        text = "\n".join(([carry] if carry else []) + [b.text for b in body])
        pages_in = [b.page for b in body if b.page is not None]
        chunk_heading = next((b.text for b in body if b.is_heading), heading)
        chunks.append(
            Chunk(
                ordinal=len(chunks),
                text=text,
                heading=chunk_heading[:300] if chunk_heading else None,
                page_start=min(pages_in) if pages_in else None,
                page_end=max(pages_in) if pages_in else None,
                token_count=count(text),
            )
        )
        carry = _tail(" ".join(b.text for b in body if not b.is_heading), overlap, count)
        parts = []

    for block in blocks:
        if block.is_heading:
            # A heading starts a new chunk once the current one has real content.
            if any(not b.is_heading for b in parts) and count(_joined(parts, carry)) >= target // 2:
                flush()
            heading = block.text
            parts.append(block)
            continue
        candidate = _joined([*parts, block], carry)
        if count(candidate) > target and any(not b.is_heading for b in parts):
            # Close the chunk before this block, keeping trailing headings with what follows.
            trailing = []
            while parts and parts[-1].is_heading:
                trailing.insert(0, parts.pop())
            flush()
            parts = trailing
            if count(_joined([*parts, block], carry)) > max_tokens:
                carry = ""  # never let the overlap push a chunk over the hard cap
        parts.append(block)
    flush()
    return chunks


def _joined(parts: list[Block], carry: str) -> str:
    return "\n".join(([carry] if carry else []) + [b.text for b in parts])
