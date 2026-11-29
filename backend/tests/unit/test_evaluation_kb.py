"""The Kartivo knowledge-base builder (app/evaluation/kb.py)."""

from __future__ import annotations

from pathlib import Path

import pymupdf

from app.documents.validation import title_from_filename
from app.evaluation.kb import MANIFEST, markdown_to_html, normalise_money, render_pdf


def test_manifest_has_20_documents_13_pdfs_and_upload_titles() -> None:
    assert len(MANIFEST) == 20
    assert sum(d.kind == "pdf" for d in MANIFEST) == 13
    assert len({d.stem for d in MANIFEST}) == 20
    for doc in MANIFEST:  # the title the upload path would give the same file
        assert doc.title == title_from_filename(doc.filename)


def test_markdown_subset_to_html() -> None:
    html = markdown_to_html(
        "# Title\n\nSome **bold** text\ncontinues.\n\n- one\n- two\n\n| A | B |\n|---|---|\n| x | ₹5 |\n"
    )
    assert "<h1>Title</h1>" in html
    assert "<p>Some <b>bold</b> text continues.</p>" in html
    assert "<ul>\n<li>one</li>\n<li>two</li>\n</ul>" in html
    assert "<p>A | B</p>" in html and "<p>x | Rs. 5</p>" in html  # separator row dropped
    assert "---" not in html


def test_money_forms_compare_equal() -> None:
    assert normalise_money("costs Rs. 1,499 or Rs.179") == "costs ₹1,499 or ₹179"


def test_pdf_round_trip_keeps_text_and_paginates(tmp_path: Path) -> None:
    md = (
        "# Plans\n\n## Prices\n\nKartivo Plus Annual costs ₹1,499 per year.\n"
        + ("\n## Filler\n\n" + "Long paragraph text for pagination. " * 120) * 3
    )
    path = render_pdf(md, tmp_path / "plans.pdf", title="Plans")
    doc = pymupdf.open(path)
    assert doc.page_count >= 2
    first = doc[0].get_text("text", sort=True)
    assert "Plans" in first and "Prices" in first
    assert "Kartivo Plus Annual costs ₹1,499 per year." in normalise_money(" ".join(first.split()))
    assert "Page 1" in first  # the repeated footer the cleaner is meant to remove
