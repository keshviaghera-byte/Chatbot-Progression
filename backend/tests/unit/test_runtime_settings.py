"""Runtime settings: field rules, cross-field budget rules, lenient loading (v2-architecture §11.4)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.admin.runtime import (
    MIN_MESSAGE_RESERVE_TOKENS,
    RuntimeSettings,
    budget_preview,
    merge_lenient,
    problems,
    worst_case_system_tokens,
)
from app.core.config import Settings
from app.providers.registry import ModelRegistry

REGISTRY = ModelRegistry.load()


def seed(**overrides: object) -> RuntimeSettings:
    return RuntimeSettings.seed(Settings(_env_file=None, **overrides), REGISTRY)


def with_(rs: RuntimeSettings, **changes: object) -> RuntimeSettings:
    return RuntimeSettings.model_validate({**rs.model_dump(), **changes})


def fields(rs: RuntimeSettings) -> set[str]:
    return {p["field"] for p in problems(rs, REGISTRY)}


def test_default_seeds_are_consistent() -> None:
    rs = seed()
    assert problems(rs, REGISTRY) == []
    assert rs.default_model == REGISTRY.default_model
    assert set(rs.allowed_models) == {m.id for m in REGISTRY.all()}


def test_seed_truncates_overlong_env_text() -> None:
    rs = seed(default_system_prompt="x" * 5000, business_name="")
    assert len(rs.instructions) == 2000
    assert rs.business_name == "Our company"


def test_field_rules_reject_bad_values() -> None:
    rs = seed()
    for bad in (
        {"context_budget_tokens": 10},
        {"retrieval_top_k": 0},
        {"retrieval_min_score": 1.5},
        {"usage_day_timezone": "Mars/Base"},
        {"allowed_models": []},
        {"unknown_field": 1},
    ):
        with pytest.raises(ValidationError):
            with_(rs, **bad)


def test_budget_too_small_for_system_message_and_minimum_evidence() -> None:
    rs = with_(seed(), context_budget_tokens=900)
    assert "context_budget_tokens" in fields(rs)


def test_evidence_rules() -> None:
    rs = seed()
    assert "evidence_min_tokens" in fields(with_(rs, evidence_min_tokens=rs.evidence_budget_tokens + 1))
    assert "attachment_evidence_tokens" in fields(
        with_(rs, attachment_evidence_tokens=rs.evidence_budget_tokens + 1)
    )
    assert "attachment_inline_max_tokens" in fields(
        with_(rs, attachment_inline_max_tokens=rs.attachment_evidence_tokens + 1)
    )
    s = worst_case_system_tokens(rs)
    too_much = rs.context_budget_tokens - s - MIN_MESSAGE_RESERVE_TOKENS + 1
    assert "evidence_budget_tokens" in fields(with_(rs, evidence_budget_tokens=too_much))


def test_longer_instructions_shrink_what_fits() -> None:
    rs = seed()
    longer = with_(rs, instructions="word " * 400)  # 2000 chars ≈ 500 tokens
    assert worst_case_system_tokens(longer) > worst_case_system_tokens(rs)


def test_model_rules() -> None:
    rs = seed()
    other = next(m.id for m in REGISTRY.all() if m.id != rs.default_model)
    assert "allowed_models" in fields(with_(rs, allowed_models=[rs.default_model, "no/such-model"]))
    assert "default_model" in fields(with_(rs, allowed_models=[other]))
    assert "default_max_tokens" in fields(with_(rs, default_max_tokens=10_000))


def test_budget_plus_reply_must_fit_the_per_request_ceiling() -> None:
    rs = with_(seed(), context_budget_tokens=7800, evidence_budget_tokens=1200, default_max_tokens=800)
    assert "context_budget_tokens" in fields(rs)  # 7800 + 800 > 8000 TPM


def test_budget_preview_adds_up() -> None:
    rs = seed()
    p = budget_preview(rs, REGISTRY)
    assert (
        p.system_tokens + p.evidence_tokens + p.min_message_tokens + p.history_tokens
        == rs.context_budget_tokens
    )
    assert p.request_tokens == rs.context_budget_tokens + rs.default_max_tokens
    assert p.messages_per_minute == round(8000 / p.request_tokens, 1)


def test_merge_lenient_keeps_valid_values_and_drops_invalid_ones() -> None:
    rs = merge_lenient(
        seed(),
        {"retrieval_top_k": 5, "retrieval_min_score": 7, "removed_setting": True, "business_name": "Acme"},
        REGISTRY,
    )
    assert rs.retrieval_top_k == 5
    assert rs.retrieval_min_score == seed().retrieval_min_score
    assert rs.business_name == "Acme"


def test_merge_lenient_falls_back_when_a_model_was_removed() -> None:
    rs = merge_lenient(seed(), {"default_model": "gone/model", "allowed_models": ["gone/model"]}, REGISTRY)
    assert rs.default_model == REGISTRY.default_model
    assert rs.allowed_models == [REGISTRY.default_model]
