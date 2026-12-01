"""V5: what may be remembered (app/memory/rules.py)."""

from __future__ import annotations

import pytest

from app.memory import rules


@pytest.mark.parametrize(
    "text",
    [
        "Prefers replies in Hindi.",
        "Lives in Pune.",
        "Says they have Kartivo Plus.",
        "Wears size L.",
        "Has a shoe size of 9 UK.",
        "Prefers short answers in bullet points.",
        "Has an open refund for order KRT-104213 (10 days so far).",
        "Waiting on support ticket TKT-000012 about a cracked screen.",
        "Prefers paying with a partner bank card.",
        "Owns a Zyro Note 12 phone.",
    ],
)
def test_useful_memories_pass(text: str) -> None:
    assert rules.sensitive_reason(text) is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Card 4111 1111 1111 1111 failed.", "payment"),
        ("Asked about the CVV on their card.", "payment"),
        ("Their OTP was 482913.", "secret"),
        ("Uses the password hunter2.", "secret"),
        ("Their UPI PIN is set.", "payment"),
        ("Aadhaar 1234 5678 9012.", "government_id"),
        ("PAN ABCDE1234F.", "government_id"),
        ("Email: asha@example.com.", "contact_details"),
        ("Phone +91 98765 43210.", "contact_details"),
        ("Lives at 12 MG Road.", "address"),
        ("Lives in 560038.", "address"),
        ("Is diabetic.", "health"),
        ("Is pregnant.", "health"),
        ("Fasts during Navratri.", "sensitive_category"),
        ("Is a Muslim.", "sensitive_category"),
        ("Wife wears size M.", "other_people"),
        ("Buying a gift for their friend.", "other_people"),
        ("Is the shop admin.", "identity_claim"),
    ],
)
def test_sensitive_and_other_people_are_refused(text: str, reason: str) -> None:
    assert rules.sensitive_reason(text) == reason


def test_pin_code_word_is_an_address_not_a_secret() -> None:
    assert rules.sensitive_reason("Asked if their PIN code gets one-day delivery.") is None


def test_allowlist() -> None:
    assert rules.check("preference", "reply_language", "Prefers Hindi.") is None
    assert rules.check("context", None, "Open refund.") is None
    assert rules.check("profile", "salary", "Earns a lot.") == "unknown_key"
    assert rules.check("secret", None, "x") == "unknown_kind"
    assert rules.check("context", "city", "x") == "unknown_key"
    assert rules.check("profile", None, "  ") == "empty"
    assert rules.check("profile", None, "x" * 201) == "too_long"


def test_quotes_are_masked_but_keep_our_own_numbers() -> None:
    quote = "My refund for krt-104213 hasn't come, call me on +91 98765 43210 or asha@example.com"
    masked = rules.mask_quote(quote)
    assert "KRT-104213" in masked
    assert "98765" not in masked and "asha@" not in masked
    assert rules.mask_quote(None) is None
    assert len(rules.mask_quote("x" * 500)) == rules.MAX_QUOTE
