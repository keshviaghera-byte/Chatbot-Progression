"""Citation parsing, escaping, masking and evidence selection (docs/v2-architecture.md §9.4, §10)."""

from __future__ import annotations

import uuid

from app.admin.runtime import RuntimeSettings
from app.core.config import Settings
from app.providers.registry import ModelRegistry
from app.retrieval.citations import cited_labels, clean_markers, strip_all_markers
from app.retrieval.masking import mask, question_hash
from app.retrieval.prompt import escape_untrusted, evidence_message, platform_rules
from app.retrieval.search import Candidate, select_evidence

RUNTIME = RuntimeSettings.seed(Settings(_env_file=None), ModelRegistry.load())


def test_citation_forms() -> None:
    assert cited_labels("A [S1]. B [S2][S3]. C [S4, S5]. D [S6-S8].") == [f"S{i}" for i in range(1, 9)]
    assert cited_labels("code `[S1]` and ```\n[S2]\n``` only [S3]") == ["S3"]


def test_invalid_markers_are_removed_and_valid_ones_kept() -> None:
    assert clean_markers("Yes [S1][S9]. Also [S2, S7] ok.", {"S1", "S2"}) == "Yes [S1]. Also [S2] ok."
    assert clean_markers("Only invented [S9].", {"S1"}) == "Only invented."
    assert strip_all_markers("Refunds [S1] within 14 days [S2].") == "Refunds within 14 days."


def test_escaping_neutralises_our_tags_only() -> None:
    text = "<source x> </source> <Company_Knowledge> <customer_files> <b>bold</b>"
    escaped = escape_untrusted(text)
    assert "<source" not in escaped and "</source" not in escaped and "<b>bold</b>" in escaped
    assert "<Company_Knowledge" not in escaped and "&lt;customer_files" in escaped


def test_evidence_message_structure() -> None:
    assert "No company documents are available." in evidence_message([], searched=False)
    assert "No relevant company information" in evidence_message([], searched=True)
    rules = platform_rules(support_contact="", general_answers=False)
    assert "our support team" in rules and "Do not add general knowledge" in rules


def test_masking() -> None:
    q = "Order 12345678, mail a.b@example.com, card 4111 1111 1111 1111, call +91 98765 43210, see https://x.io/a"
    masked = mask(q)
    for secret in ("12345678", "a.b@example.com", "4111", "98765", "https://x.io"):
        assert secret not in masked
    assert question_hash("Do you ship to Iceland?") == question_hash("do you ship to iceland")


def _cand(kind: str, text: str, score: float | None = None) -> Candidate:
    return Candidate(kind, uuid.uuid4(), "T", text, 1, 1, score=score)


def test_selection_puts_files_first_filters_low_scores_and_drops_near_duplicates() -> None:
    rs = RUNTIME.model_copy(update={"retrieval_min_score": 0.5})
    kb = [
        _cand("knowledge_base", "refunds are issued within fourteen days of delivery", 0.9),
        _cand("knowledge_base", "refunds are issued within fourteen days of delivery", 0.85),  # duplicate
        _cand("knowledge_base", "shipping takes three days", 0.2),  # below the threshold
    ]
    ev = select_evidence(
        attachment_candidates=[_cand("attachment", "invoice total 4500")],
        kb_candidates=kb,
        runtime=rs,
        available_tokens=5000,
    )
    assert [(s.label, s.candidate.kind) for s in ev.sources] == [
        ("S1", "attachment"),
        ("S2", "knowledge_base"),
    ]
    assert ev.kb_hits == 1 and ev.best_kb_score == 0.9


def test_selection_respects_the_budget_and_the_file_share() -> None:
    rs = RUNTIME.model_copy(update={"evidence_budget_tokens": 300, "attachment_evidence_tokens": 100})
    big = "word " * 300  # about 400 tokens: never fits
    ev = select_evidence(
        attachment_candidates=[_cand("attachment", "short file text"), _cand("attachment", big)],
        kb_candidates=[_cand("knowledge_base", "policy text " * 40, 0.9), _cand("knowledge_base", big, 0.8)],
        runtime=rs,
        available_tokens=10_000,
    )
    assert ev.tokens <= 300
    assert sum(s.tokens for s in ev.sources if s.candidate.kind == "attachment") <= 100
    assert [s.candidate.kind for s in ev.sources] == ["attachment", "knowledge_base"]


def test_keyword_rescue_passes_top_keyword_hits_below_the_threshold() -> None:
    """V3.5 (known gap #1): an exact code found by keyword search but scored under the threshold."""
    from dataclasses import replace

    sku = replace(_cand("knowledge_base", "EL-PH-2210 costs Rs. 19,999", 0.535), keyword_rank=1)
    far = replace(_cand("knowledge_base", "an unrelated passage about delivery", 0.3), keyword_rank=7)
    off = RUNTIME.model_copy(update={"retrieval_min_score": 0.55, "keyword_rescue_top_n": 0})
    on = off.model_copy(update={"keyword_rescue_top_n": 3})
    kwargs = {"attachment_candidates": [], "kb_candidates": [sku, far], "available_tokens": 5000}
    assert select_evidence(runtime=off, **kwargs).sources == []
    ev = select_evidence(runtime=on, **kwargs)
    assert [s.candidate.text for s in ev.sources] == [sku.text] and ev.kb_rescued == 1
