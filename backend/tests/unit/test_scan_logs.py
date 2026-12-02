"""V6 step 5: the log scanner finds what must never be logged, and leaves normal log lines alone."""

from __future__ import annotations

import json

from scripts.scan_logs import luhn, scan_line


def rules(line: str, **kw: object) -> set[str]:
    return {r for r, _ in scan_line(line, set(), **kw)}  # type: ignore[arg-type]


def test_luhn() -> None:
    assert luhn("4111111111111111") and not luhn("4111111111111112")


def test_finds_secrets_and_personal_data() -> None:
    assert "api_key" in rules("calling groq with gsk_abcdefghijklmnopqrstu123")
    assert "bearer_token" in rules("Authorization: Bearer abcdefghijklmnopqrstuvwxyz")
    assert "card_number" in rules("paid with 4111 1111 1111 1111 today")
    assert "phone_in" in rules("call me on +91 98765 43210")
    assert "aadhaar_like" in rules("id 2345 6789 0123")
    assert "email" in rules("from someone@gmail.com")
    assert "password_field" in rules('{"event": "x", "password": "hunter22"}')
    assert "content_field" in rules(json.dumps({"event": "chat", "content": "my private question"}))


def test_normal_log_lines_are_clean() -> None:
    line = json.dumps(
        {
            "event": "request",
            "method": "POST",
            "path": "/api/conversations/0b3f6c1e-9d2a-4b8e-a1f0-2c3d4e5f6a7b/messages",
            "status": 200,
            "duration_ms": 1234567890123.5,
            "request_id": "1234567890123456789",
            "timestamp": "2026-12-02T06:17:37.861386Z",
        }
    )
    assert rules(line) == set()
    assert rules("load user load-1@example.com", allow_domains=("@example.com",)) == set()
