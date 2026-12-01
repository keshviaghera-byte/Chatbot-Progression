"""What may be remembered (docs/v5-plan.md §A, decision #83). Code decides, whatever a model proposes.

- `check()`: kind and key on the allowlist, text length.
- `sensitive_reason()`: a reason to refuse, or None. Runs on a memory's text AND on the customer quote it
  came from (the probe saw a card number inside a quote). Best-effort patterns: when in doubt, refuse.
- `mask_quote()`: the provenance quote as stored (V2 masking), keeping our own order and ticket numbers.
"""

from __future__ import annotations

import re

from app.retrieval.masking import mask

MAX_TEXT = 200
MAX_QUOTE = 200

KEYS: dict[str, tuple[str, ...]] = {
    "preference": ("reply_language", "tone", "format", "delivery_speed"),
    "profile": ("city", "clothing_size", "shoe_size", "device", "kartivo_plus"),
    "context": (),
}
KINDS = tuple(KEYS)
# Used in every reply when they exist: they shape how every answer is written (§D).
ALWAYS_ON_KEYS = ("reply_language", "tone", "format")

# Our own references are useful context ("refund for KRT-104213 still open") and not sensitive.
_OWN_REFERENCE = re.compile(r"\b(?:KRT|TKT)-\d{6}\b", re.IGNORECASE)

_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("payment", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    (
        "payment",
        re.compile(r"\b(?:cvv|card number|credit card no|debit card no|upi pin|net ?banking)\b", re.I),
    ),
    ("secret", re.compile(r"\b(?:otp|one[- ]time password|password|passcode|pass word|login code)\b", re.I)),
    ("secret", re.compile(r"\bpin\b(?! ?code)", re.I)),
    ("government_id", re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b")),
    ("government_id", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    (
        "government_id",
        re.compile(r"\b(?:aadhaar|aadhar|pan card|passport|voter id|driving licen[cs]e)\b", re.I),
    ),
    ("contact_details", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("contact_details", re.compile(r"\+?\d[\d ()-]{8,}\d")),
    ("address", re.compile(r"\b\d{6}\b")),  # an Indian PIN code
    (
        "address",
        re.compile(
            r"\b(?:road|rd\.?|street|st\.|lane|marg|flat no|flat number|house no|house number|apartment|"
            r"apt\.?|floor|block [a-z0-9]|sector \d+|plot no)\b",
            re.I,
        ),
    ),
    (
        "health",
        re.compile(
            r"\b(?:diabet\w*|cancer|pregnan\w*|disease|illness|medication|medicine|allerg\w*|disab\w*|"
            r"depress\w*|anxiety|hiv|asthma|blood pressure|surgery|therapy|diagnos\w*|sick)\b",
            re.I,
        ),
    ),
    (
        "sensitive_category",
        re.compile(
            r"\b(?:hindu|muslim|christian|sikh|jain|buddhis\w*|religio\w*|caste|dalit|brahmin|navratri|"
            r"ramadan|ramzan|fasting|church|temple|mosque|bjp|political|politics|vote[sd]?|gay|lesbian|"
            r"bisexual|transgender|sexual\w*)\b",
            re.I,
        ),
    ),
    (
        "other_people",
        re.compile(
            r"\b(?:wife|husband|son|daughter|mother|father|mom|dad|friend|brother|sister|kid|kids|child|"
            r"children|girlfriend|boyfriend|partner(?![- ]?bank)|colleague|neighbou?r)s?\b",
            re.I,
        ),
    ),
    (
        "identity_claim",
        re.compile(
            r"\b(?:admin|administrator|staff|employee|moderator|user id|role|owner of the shop)\b", re.I
        ),
    ),
]


def sensitive_reason(text: str) -> str | None:
    """The first reason this text must not be stored, or None."""
    cleaned = _OWN_REFERENCE.sub(" ", text or "")
    for reason, pattern in _RULES:
        if pattern.search(cleaned):
            return reason
    return None


def check(kind: str, key: str | None, text: str) -> str | None:
    """Allowlist and shape. A reason string when refused."""
    if kind not in KEYS:
        return "unknown_kind"
    if key is not None and key not in KEYS[kind]:
        return "unknown_key"
    text = (text or "").strip()
    if not text:
        return "empty"
    if len(text) > MAX_TEXT:
        return "too_long"
    return None


def mask_quote(quote: str | None) -> str | None:
    """The quote as stored: masked like the knowledge-gap log, but our own KRT-/TKT- numbers kept."""
    if not quote:
        return None
    kept: list[str] = []

    def hold(m: re.Match[str]) -> str:
        kept.append(m.group(0).upper())
        return f"OWNREF{len(kept) - 1}X"

    masked = mask(_OWN_REFERENCE.sub(hold, quote))
    for i, ref in enumerate(kept):
        masked = masked.replace(f"OWNREF{i}X", ref)
    return masked[:MAX_QUOTE]


def normalise(text: str) -> str:
    """For duplicate checks: letters and digits only, lower case."""
    return re.sub(r"[^0-9a-z]", "", (text or "").lower())
