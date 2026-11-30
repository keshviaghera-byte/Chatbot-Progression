"""Retrieval metrics and the dataset checks (app/evaluation/metrics.py, dataset.py)."""

from __future__ import annotations

import dataclasses
import math
from pathlib import Path

import pytest

from app.evaluation.dataset import Case, load_cases, load_subset, match_key, validate
from app.evaluation.metrics import (
    Hit,
    doc_hit,
    evidence_recall,
    first_relevant_rank,
    ndcg,
    percentile,
    reciprocal_rank,
)

KARTIVO = Path("/docs/eval/kartivo")


def case(evidence: list[str], sources: tuple[str, ...] = ("Returns policy",)) -> Case:
    return Case(
        id="t",
        question="q",
        answerable=True,
        expected_sources=sources,
        evidence=tuple(evidence),
        expected_facts=(),
        tags=frozenset({"one_chunk"}),
        evidence_keys=tuple(match_key(e) for e in evidence),
    )


def hits(*items: tuple[str, str]) -> list[Hit]:
    return [Hit(i + 1, title, text, 0.6) for i, (title, text) in enumerate(items)]


def test_match_key_ignores_money_format_punctuation_and_line_breaks() -> None:
    assert match_key("Annual costs Rs. 1,499 per\nyear.") == match_key("Annual costs ₹1,499 per year")
    assert match_key("| Mobiles | 7 days |") == match_key("Mobiles 7 days")


def test_relevance_needs_an_expected_source_and_a_quote() -> None:
    c = case(["within 7 days of delivery"])
    hs = hits(
        ("Faq", "Phones can be returned within 7 days of delivery."),  # right text, unlisted source
        ("Returns policy", "Fashion has 30 days."),  # right source, wrong text
        ("Returns policy", "Mobiles: within 7 days of delivery, replacement only."),
    )
    assert first_relevant_rank(c, hs) == 3
    assert reciprocal_rank(c, hs) == pytest.approx(1 / 3)
    assert doc_hit(c, hs, 2) is True  # document-level ignores the text


def test_evidence_recall_counts_distinct_quotes_up_to_k() -> None:
    c = case(["quote one here", "quote two here"])
    hs = hits(
        ("Returns policy", "quote one here"),
        ("Returns policy", "nothing"),
        ("Returns policy", "quote two here"),
    )
    assert evidence_recall(c, hs, 1) == 0.5
    assert evidence_recall(c, hs, 3) == 1.0


def test_ndcg_rewards_order_and_ignores_repeated_quotes() -> None:
    c = case(["alpha quote", "beta quote"])
    perfect = hits(("Returns policy", "alpha quote"), ("Returns policy", "beta quote"))
    late = hits(("Returns policy", "x"), ("Returns policy", "alpha quote"), ("Returns policy", "beta quote"))
    repeated = hits(("Returns policy", "alpha quote"), ("Returns policy", "alpha quote again"))
    assert ndcg(c, perfect) == pytest.approx(1.0)
    ideal = 1 + 1 / math.log2(3)
    assert ndcg(c, late) == pytest.approx((1 / math.log2(3) + 1 / math.log2(4)) / ideal)
    assert ndcg(c, repeated) == pytest.approx(1 / ideal)  # the second chunk adds no new quote


def test_percentile() -> None:
    assert percentile([5, 1, 3, 2, 4], 50) == 3
    assert percentile([], 50) is None


@pytest.mark.skipif(not KARTIVO.exists(), reason="docs/ is mounted at /docs in the tests container")
def test_kartivo_dataset_is_valid() -> None:
    cases = load_cases(KARTIVO / "dataset.yaml")
    assert len(cases) >= 100
    assert validate(cases, KARTIVO / "kb", load_subset(KARTIVO / "judge-subset.yaml")) == []
    assert len(load_subset(KARTIVO / "judge-subset.yaml")) == 25


@pytest.mark.skipif(not KARTIVO.exists(), reason="docs/ is mounted at /docs in the tests container")
def test_validate_rejects_yaml_booleans_in_facts() -> None:
    # A bare `no` in a YAML list loads as False and would crash the judge prompt.
    good = load_cases(KARTIVO / "dataset.yaml")[0]
    bad = dataclasses.replace(good, expected_facts=(False, "x"))
    assert any("non-text" in p for p in validate([bad], KARTIVO / "kb"))


def test_compare_latest_skips_answer_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.evaluation import run

    (tmp_path / "20261130-060000-retrieval.json").write_text('{"label": "retrieval"}')
    (tmp_path / "20261130-070000-answers-b1.json").write_text('{"label": "answers"}')
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    assert run.load_previous("latest") == {"label": "retrieval"}
