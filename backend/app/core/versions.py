"""V6: short, stable version ids for prompts (roadmap §36 "model and prompt version records").

A prompt version is a hash of the fixed text that shapes a call: the templates and rules in code plus the
admin's business instructions, never the customer's message, evidence or memories. Two `llm_calls` rows
with the same `prompt_version` were made with the same instructions, so a change in quality or cost can be
tied to the prompt change that caused it.
"""

from __future__ import annotations

import hashlib


def prompt_version(*parts: str) -> str:
    """12 hex characters of SHA-256 over the parts (order matters)."""
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
