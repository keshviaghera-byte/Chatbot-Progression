"""Build the fictional Kartivo knowledge base from its reviewable text sources (docs/v3-discussion-notes.md).

The sources live in `docs/eval/kartivo/kb/`. TXT documents are copied as they are; the Markdown ones are
rendered to PDF here, so no binary files are committed and the PDFs always match the reviewed text
(the same approach as the Acme fixtures in `tests/fixture_files.py`).

The PDFs write money as "Rs. 1,499": none of the fonts available to PyMuPDF in our image has a ₹ glyph,
and "Rs." is common in real Indian PDFs. `normalise_money` makes the two forms comparable.
"""

from __future__ import annotations

import html
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pymupdf

COMPANY = "Kartivo Retail Private Limited"


@dataclass(frozen=True)
class KbDocument:
    stem: str
    kind: str  # "pdf" or "txt"

    @property
    def filename(self) -> str:
        return f"{self.stem}.{self.kind}"

    @property
    def title(self) -> str:
        """Same rule as the upload path (`title_from_filename`): 'faq' -> 'Faq'."""
        words = self.stem.replace("-", " ")
        return words[:1].upper() + words[1:]


MANIFEST: tuple[KbDocument, ...] = (
    KbDocument("kartivo-plus-membership", "pdf"),
    KbDocument("ordering-and-checkout", "txt"),
    KbDocument("payment-methods", "pdf"),
    KbDocument("offers-coupons-and-coins", "txt"),
    KbDocument("delivery-policy", "pdf"),
    KbDocument("order-tracking-guide", "txt"),
    KbDocument("cancellation-policy", "txt"),
    KbDocument("returns-policy", "pdf"),
    KbDocument("refunds-policy", "pdf"),
    KbDocument("exchange-and-trade-in", "txt"),
    KbDocument("kartivo-fulfilled-vs-seller-fulfilled", "pdf"),
    KbDocument("electronics-catalogue", "pdf"),
    KbDocument("fashion-catalogue-and-size-charts", "pdf"),
    KbDocument("home-and-kitchen-catalogue", "pdf"),
    KbDocument("warranty-policy", "pdf"),
    KbDocument("kartivo-care-protection-plans", "pdf"),
    KbDocument("customer-support", "txt"),
    KbDocument("account-security-and-privacy", "pdf"),
    KbDocument("terms-of-use", "pdf"),
    KbDocument("faq", "txt"),
)

_RUPEE = re.compile(r"₹\s?")
_RS = re.compile(r"\bRs\.\s?")


def normalise_money(text: str) -> str:
    """'Rs. 1,499' and '₹1,499' compare equal after this."""
    return _RS.sub("₹", text)


def _inline(text: str) -> str:
    text = html.escape(_RUPEE.sub("Rs. ", text))
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)


def markdown_to_html(md: str) -> str:
    """The small Markdown subset our sources use: headings, paragraphs, bullets and tables."""
    out: list[str] = []
    para: list[str] = []
    in_list = False

    def flush_para() -> None:
        if para:
            out.append(f"<p>{_inline(' '.join(para))}</p>")
            para.clear()

    def close_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in md.splitlines():
        line = raw.strip()
        if not line:
            flush_para()
            close_list()
            continue
        heading = re.match(r"^(#{1,3})\s+(.*)$", line)
        if heading:
            flush_para()
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
        elif line.startswith("|"):
            flush_para()
            close_list()
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue  # the separator row
            out.append(f"<p>{_inline(' | '.join(cells))}</p>")
        elif re.match(r"^[-*]\s+", line):
            flush_para()
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(re.sub(r'^[-*]\s+', '', line))}</li>")
        else:
            close_list()
            para.append(line)
    flush_para()
    close_list()
    return "\n".join(out)


_CSS = """
body { font-family: sans-serif; font-size: 10pt; }
h1 { font-size: 17pt; margin-bottom: 8pt; }
h2 { font-size: 13pt; margin-top: 12pt; margin-bottom: 4pt; }
h3 { font-size: 11pt; margin-top: 8pt; margin-bottom: 3pt; }
p, li { margin-bottom: 4pt; }
"""


def render_pdf(md: str, path: Path, *, title: str) -> Path:
    story = pymupdf.Story(html=markdown_to_html(md), user_css=_CSS)
    page_rect = pymupdf.paper_rect("a4")
    body = page_rect + (54, 54, -54, -64)
    writer = pymupdf.DocumentWriter(str(path))
    more = True
    while more:
        device = writer.begin_page(page_rect)
        more, _ = story.place(body)
        story.draw(device)
        writer.end_page()
    writer.close()
    # A repeated footer, like real policy PDFs; the cleaner removes lines repeated on most pages.
    doc = pymupdf.open(path)
    for number, page in enumerate(doc, start=1):
        page.insert_text((54, page_rect.height - 36), f"{COMPANY} · {title}", fontsize=8)
        page.insert_text((page_rect.width - 100, page_rect.height - 36), f"Page {number}", fontsize=8)
    doc.saveIncr()
    doc.close()
    return path


def build(source_dir: Path, out_dir: Path) -> list[tuple[KbDocument, Path]]:
    """Render every manifest document into `out_dir`; returns (document, file) in manifest order."""
    out_dir.mkdir(parents=True, exist_ok=True)
    built: list[tuple[KbDocument, Path]] = []
    for doc in MANIFEST:
        target = out_dir / doc.filename
        if doc.kind == "txt":
            shutil.copyfile(source_dir / f"{doc.stem}.txt", target)
        else:
            md = (source_dir / f"{doc.stem}.md").read_text(encoding="utf-8")
            render_pdf(md, target, title=doc.title)
        built.append((doc, target))
    return built
