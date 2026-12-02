"""V6 step 2: request metrics recorder, route templates and cost estimates."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core.metrics import MetricsRecorder, route_template
from app.providers.registry import ModelRegistry


def test_route_template_uses_the_matched_route_or_hides_ids() -> None:
    route = SimpleNamespace(path="/api/conversations/{conversation_id}/messages")
    assert route_template({"route": route, "path": "/api/conversations/abc/messages"}) == route.path
    raw = "/api/conversations/0b3f6c1e-9d2a-4b8e-a1f0-2c3d4e5f6a7b/messages/42"
    assert route_template({"path": raw}) == "/api/conversations/{id}/messages/{id}"


def test_buffer_is_bounded_and_counts_dropped_rows() -> None:
    rec = MetricsRecorder(None, max_buffer=3)
    for i in range(5):
        rec.record(method="GET", route="/api/x", status=200, duration_ms=i)
    assert rec.dropped == 2 and [r["duration_ms"] for r in rec._buffer] == [2, 3, 4]


async def test_a_failed_flush_keeps_the_rows_for_later() -> None:
    class Broken:
        def __call__(self) -> Broken:
            return self

        async def __aenter__(self) -> None:
            raise ConnectionError("db down")

        async def __aexit__(self, *exc: object) -> None:
            return None

    rec = MetricsRecorder(Broken(), max_buffer=10)  # type: ignore[arg-type]
    rec.record(method="GET", route="/api/x", status=200, duration_ms=5)
    assert await rec.flush() == 0
    assert len(rec._buffer) == 1 and rec.written == 0


def test_cost_estimates_use_the_dated_price_table() -> None:
    reg = ModelRegistry.load()
    assert reg.pricing_checked == "2026-12-02" and reg.pricing_source
    qwen = reg.get("qwen/qwen3.8-27b")
    assert qwen.preview is True
    # 1,700 input + 200 output tokens: a typical chat turn with evidence (docs/eval/performance.md).
    assert qwen.cost_usd(1700, 200) == pytest.approx((1700 * 0.80 + 200 * 4.00) / 1e6)
    oss = reg.get("openai/gpt-oss-20b")
    assert oss.preview is False and oss.cost_usd(1_000_000, 0) == pytest.approx(0.17)
    assert qwen.model_copy(update={"price_input_per_m": None}).cost_usd(1, 1) is None
