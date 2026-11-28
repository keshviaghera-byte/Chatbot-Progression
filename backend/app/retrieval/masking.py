"""Mask personal details in knowledge-gap questions before storing them (§10.6, S19). Best effort."""

from __future__ import annotations

import hashlib
import re

_PATTERNS = [
    re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),  # emails
    re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE),  # URLs
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),  # card-like numbers
    re.compile(r"\+?\d[\d ()-]{7,}\d"),  # phone numbers
    re.compile(r"\b[A-Z]{0,5}-?\d{6,}\b", re.IGNORECASE),  # long IDs (orders, accounts)
    re.compile(r"\d{6,}"),  # any run of 6+ digits left
]
MAX_LEN = 500


def mask(question: str) -> str:
    text = " ".join(question.split())
    for pattern in _PATTERNS:
        text = pattern.sub("[redacted]", text)
    return text[:MAX_LEN]


def question_hash(masked: str) -> str:
    normalised = re.sub(r"[^\w\s\[\]]", "", masked.lower())
    return hashlib.sha256(" ".join(normalised.split()).encode()).hexdigest()
