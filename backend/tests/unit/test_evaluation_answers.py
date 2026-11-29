"""Answer-evaluation helpers (app/evaluation/answers.py): judge parsing, citation check, pacing."""

from __future__ import annotations

from app.evaluation import answers
from app.evaluation.answers import Pacer, citation_check, parse_judge
from app.evaluation.dataset import Case


def case(answerable: bool = True, sources: tuple[str, ...] = ("Returns policy",)) -> Case:
    return Case("c", "q", answerable, sources if answerable else (), (), (), frozenset())


def test_parse_judge_reads_json_even_with_surrounding_text() -> None:
    text = 'Here you go:\n{"faithfulness": 0.8, "relevancy": 1, "correctness": null, "abstention": 1}\nDone.'
    assert parse_judge(text) == {"faithfulness": 0.8, "relevancy": 1, "correctness": None, "abstention": 1}
    assert parse_judge("not json at all") is None
    assert parse_judge('{"score": 3}') is None  # not the rubric's shape


def test_citation_check_against_expected_sources() -> None:
    sources = [
        {"label": "S1", "title": "Faq", "cited": True},
        {"label": "S2", "title": "Returns policy", "cited": False},
    ]
    out = citation_check(case(), {"sources": sources})
    assert out == {"cited_titles": ["Faq"], "has_citation": True, "citation_correct": False}
    sources[1]["cited"] = True
    assert citation_check(case(), {"sources": sources})["citation_correct"] is True
    assert citation_check(case(answerable=False), {"sources": sources})["citation_correct"] is None


async def test_pacer_waits_when_the_minute_budget_is_used(monkeypatch) -> None:
    clock = [1000.0]
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)
        clock[0] += s

    monkeypatch.setattr(answers.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(answers.asyncio, "sleep", fake_sleep)
    pacer = Pacer()
    await pacer.wait_for(4000)
    pacer.spent(4000)
    await pacer.wait_for(2000)  # 6,000 fits in 7,000: no wait
    assert slept == []
    pacer.spent(2000)
    await pacer.wait_for(4000)  # 10,000 would exceed: wait until the first call leaves the window
    assert len(slept) == 1 and slept[0] > 60
