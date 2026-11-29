"""Cleaning, chunking, the extractor client and the real embedder (docs/v2-architecture.md §7.2, §8)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.embeddings.fake import FakeEmbedder
from app.ingestion import extract_client
from app.ingestion.chunking import chunk_pages, split_blocks
from app.ingestion.cleaning import clean_pages
from app.ingestion.extract_client import ExtractionError, extract_file

count = FakeEmbedder().count_tokens


# ------------------------------------------------------------------ cleaning


def test_cleaning_rejoins_hyphenation_and_normalises_whitespace() -> None:
    result = clean_pages([{"page": 1, "text": "Items are re-\nfunded   in\tfull.\r\n\n\n\nNext   para"}])
    assert result.pages[0].text == "Items are refunded in full.\n\nNext para"


def test_cleaning_expands_pdf_ligatures() -> None:
    # Found by the V3 Kartivo PDFs: PyMuPDF keeps "ﬁ"/"ﬂ" ligatures, which keyword search can't match.
    result = clean_pages([{"page": 1, "text": "The ﬁnal reﬂex: oﬃce ﬀ ﬄ"}])
    assert result.pages[0].text == "The final reflex: office ff ffl"


def test_cleaning_drops_repeated_headers_and_footers() -> None:
    bodies = ["Warranty covers faults.", "Claims need an order number.", "Bulbs are not covered."]
    pages = [{"page": i, "text": f"ACME LAMPS\n{b}\nPage {i} of 3"} for i, b in enumerate(bodies, 1)]
    result = clean_pages(pages)
    assert [p.text for p in result.pages] == bodies


def test_cleaning_never_empties_a_page() -> None:
    pages = [{"page": i, "text": f"Total {i}"} for i in (1, 2, 3)]  # every line looks "repeated"
    assert [p.text for p in clean_pages(pages).pages] == ["Total 1", "Total 2", "Total 3"]


def test_cleaning_warnings() -> None:
    mixed = clean_pages([{"page": 1, "text": "Real text"}, {"page": 2, "text": "  "}])
    assert mixed.warnings == {"pages_without_text": [2]}
    garbled = clean_pages([{"page": 1, "text": "�" * 20 + "ok"}])
    assert garbled.warnings.get("low_text_quality") is True


# ------------------------------------------------------------------ chunking


def test_blocks_detect_markdown_and_short_headings() -> None:
    blocks = split_blocks(
        [(None, "# Refunds\nItems are refunded.\n\nShipping times\nDelivery takes three days.")]
    )
    assert [(b.text, b.is_heading) for b in blocks] == [
        ("Refunds", True),
        ("Items are refunded.", False),
        ("Shipping times", True),
        ("Delivery takes three days.", False),
    ]


def test_chunks_respect_the_cap_overlap_and_page_ranges() -> None:
    pages = [(i, " ".join(f"word{i}x{j} sentence." for j in range(120))) for i in (1, 2, 3)]
    chunks = chunk_pages(pages, count=count, target=100, overlap=20, max_tokens=150)
    assert len(chunks) > 3
    assert all(c.token_count <= 150 for c in chunks)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert chunks[0].page_start == 1 and chunks[-1].page_end == 3
    # The overlap: the start of a chunk repeats the end of the previous one.
    assert chunks[1].text.split()[0] in chunks[0].text


def test_a_heading_never_ends_a_chunk_and_is_recorded() -> None:
    body = " ".join("Filler text about lamps." for _ in range(30))
    text = f"# Intro\n{body}\n\n# Refunds\nItems damaged in transit are refunded in full."
    chunks = chunk_pages([(1, text)], count=count, target=80, overlap=0, max_tokens=200)
    assert all(not c.text.rstrip().endswith("Refunds") for c in chunks)
    refund = next(c for c in chunks if "refunded in full" in c.text)
    assert refund.heading == "Refunds"


def test_oversized_paragraph_is_split_by_sentences_then_words() -> None:
    giant = "word " * 1000
    chunks = chunk_pages([(None, giant)], count=count, target=100, overlap=0, max_tokens=120)
    assert chunks and all(c.token_count <= 120 for c in chunks)


# ------------------------------------------------------------------ extractor client


async def test_extractor_runs_with_an_empty_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict = {}

    async def fake_exec(*cmd, **kwargs):
        captured.update(kwargs, cmd=cmd)
        raise RuntimeError("stop here")

    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    monkeypatch.setattr(extract_client.asyncio, "create_subprocess_exec", fake_exec)
    f = tmp_path / "a.txt"
    f.write_text("hello")
    with pytest.raises(RuntimeError):
        await extract_file(f, kind="text", max_pages=1, max_chars=100, memory_mb=256, timeout_s=5)
    assert set(captured["env"]) == {"PATH", "PYTHONDONTWRITEBYTECODE"}
    assert captured["start_new_session"] is True and captured["close_fds"] is True
    assert "app.documents.extract" in captured["cmd"]


async def test_extractor_extracts_text_and_reports_limits(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("Plain words here", encoding="utf-8")
    pages = await extract_file(f, kind="text", max_pages=1, max_chars=100, memory_mb=512, timeout_s=30)
    assert pages == [{"page": None, "text": "Plain words here"}]
    with pytest.raises(ExtractionError) as too_much:
        await extract_file(f, kind="text", max_pages=1, max_chars=5, memory_mb=512, timeout_s=30)
    assert too_much.value.code == "too_much_content"


async def test_extractor_timeout_kills_the_process(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(ExtractionError) as timeout:
        await extract_file(f, kind="text", max_pages=1, max_chars=100, memory_mb=512, timeout_s=0.01)
    assert timeout.value.code == "extraction_timeout"
    await asyncio.sleep(0)


# ------------------------------------------------------------------ the real embedder (baked into the image)


def test_fastembed_bge_offline_prefix_and_tokens() -> None:
    from app.embeddings.fastembed_impl import BGE_QUERY_PREFIX, FastEmbedEmbedder

    emb = FastEmbedEmbedder("BAAI/bge-small-en-v1.5", cache_dir="/models", threads=1)
    assert emb.dim == 384
    q = "Can I get a refund for a broken lamp?"
    assert emb.embed_query(q) == pytest.approx(emb.embed_documents([BGE_QUERY_PREFIX + q])[0], abs=1e-6)
    assert emb.embed_query(q) != pytest.approx(emb.embed_documents([q])[0], abs=1e-3)
    assert emb.count_tokens("word " * 2000) >= 2000  # not truncated at 512
