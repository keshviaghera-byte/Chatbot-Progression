"""Load and check the Kartivo evaluation dataset (docs/eval/kartivo/dataset.yaml)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.evaluation.kb import MANIFEST, normalise_money

TAGS = frozenset(
    {
        "one_chunk",
        "multi_chunk",
        "multi_document",
        "exact_lookup",
        "confusable",
        "similar_rules",
        "abbreviation",
        "paraphrase",
        "duplicate_in_faq",
        "follow_up",
        "unanswerable",
        "similar_irrelevant",
        "live_lookup",
        "adversarial",
    }
)


def match_key(text: str) -> str:
    """Compare text ignoring money format, case, punctuation, spaces and line breaks.

    PDF extraction wraps lines, rejoins hyphenated words and turns tables into "a | b" rows; the
    evidence quotes were copied from the Markdown sources. Only letters and digits are compared.
    """
    return re.sub(r"[^0-9a-z]", "", normalise_money(text).lower())


@dataclass(frozen=True)
class Turn:
    role: str
    content: str


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    answerable: bool
    expected_sources: tuple[str, ...]
    evidence: tuple[str, ...]
    expected_facts: tuple[str, ...]
    tags: frozenset[str]
    history: tuple[Turn, ...] = ()
    standalone: str | None = None
    evidence_keys: tuple[str, ...] = field(default=(), compare=False)


def load_cases(path: Path) -> list[Case]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]
    cases = []
    for c in raw:
        evidence = tuple(c.get("evidence") or ())
        cases.append(
            Case(
                id=c["id"],
                question=c["question"],
                answerable=bool(c["answerable"]),
                expected_sources=tuple(c.get("expected_sources") or ()),
                evidence=evidence,
                expected_facts=tuple(c.get("expected_facts") or ()),
                tags=frozenset(c.get("tags") or ()),
                history=tuple(Turn(t["role"], t["content"]) for t in c.get("history") or ()),
                standalone=c.get("standalone"),
                evidence_keys=tuple(match_key(e) for e in evidence),
            )
        )
    return cases


def load_subset(path: Path) -> list[str]:
    return list(yaml.safe_load(path.read_text(encoding="utf-8"))["cases"])


def source_keys(kb_dir: Path) -> dict[str, str]:
    out = {}
    for doc in MANIFEST:
        ext = "md" if doc.kind == "pdf" else "txt"
        out[doc.title] = match_key((kb_dir / f"{doc.stem}.{ext}").read_text(encoding="utf-8"))
    return out


def unlisted_sources(cases: list[Case], kb_dir: Path | dict[str, str]) -> dict[str, list[str]]:
    """Documents that contain a case's evidence quote word for word but aren't in its expected sources.

    Such a document answers the question just as well, so leaving it out would score a correct
    retrieval as a miss. The answer key should list it. `kb_dir` may also be {title: match_key(text)}.
    """
    sources = kb_dir if isinstance(kb_dir, dict) else source_keys(kb_dir)
    out: dict[str, list[str]] = {}
    for c in cases:
        extra = sorted(
            {t for t, text in sources.items() for k in c.evidence_keys if k and k in text}
            - set(c.expected_sources)
        )
        if extra:
            out[c.id] = extra
    return out


def validate(cases: list[Case], kb_dir: Path, subset: list[str] | None = None) -> list[str]:
    """Problems that would make scores meaningless; an empty list means the dataset is usable."""
    return validate_against(cases, source_keys(kb_dir), subset)


def validate_against(
    cases: list[Case],
    sources: dict[str, str],
    subset: list[str] | None = None,
    *,
    require_standalone: bool = True,
) -> list[str]:
    """`validate` for any documents: `sources` maps each document title to `match_key` of its text.

    Admin-made test sets (V3.5) are checked against the live knowledge base this way; they have no ideal
    rewrites, so `require_standalone` is off for them.
    """
    problems: list[str] = []
    seen: set[str] = set()
    for c in cases:
        if c.id in seen:
            problems.append(f"{c.id}: duplicate id")
        seen.add(c.id)
        for name in ("expected_sources", "evidence", "expected_facts"):
            if bad := [v for v in getattr(c, name) if not isinstance(v, str)]:
                # YAML reads a bare yes/no/on/off as a boolean: quote it ("no").
                problems.append(f"{c.id}: {name} has non-text values {bad!r}; quote them")
        if unknown := c.tags - TAGS:
            problems.append(f"{c.id}: unknown tags {sorted(unknown)}")
        if c.answerable and not (c.expected_sources and c.evidence):
            problems.append(f"{c.id}: answerable but has no expected source or evidence")
        if not c.answerable and c.expected_sources:
            problems.append(f"{c.id}: unanswerable but lists sources")
        if "follow_up" in c.tags and not (c.history and (c.standalone or not require_standalone)):
            problems.append(f"{c.id}: follow_up without history or standalone")
        for s in c.expected_sources:
            if s not in sources:
                problems.append(f"{c.id}: unknown source {s!r}")
        for quote, key in zip(c.evidence, c.evidence_keys, strict=True):
            if not key or not any(key in sources.get(s, "") for s in c.expected_sources):
                problems.append(f"{c.id}: evidence not found in its sources: {quote!r}")
    for cid in subset or []:
        if cid not in seen:
            problems.append(f"judge subset: unknown case {cid}")
    for cid, extra in unlisted_sources(cases, sources).items():
        problems.append(
            f"{cid}: evidence also appears word for word in {extra}; add them to expected_sources"
        )
    return problems
