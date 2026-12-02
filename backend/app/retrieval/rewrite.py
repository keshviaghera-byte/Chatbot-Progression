"""LLM query rewriting for follow-up messages (V3 step 6, roadmap §19.3, decision D7).

Turns "And for laptops?" into "What is the return window for laptops?" using the earlier turns, so
search sees the subject. Only for messages with history: a first message is already standalone, and
every rewrite costs an LLM call. Measured with `dev.sh eval --query llm` (docs/eval/rewrite.md).
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from app.providers.base import ChatMessage, ChatRequest, ProviderAdapter, Usage
from app.providers.registry import ModelInfo
from app.retrieval.prompt import escape_untrusted

INSTRUCTIONS = (
    "You rewrite a customer's latest message into one standalone search query for a company's help "
    "documents. Use the earlier conversation only to fill in what the latest message refers to "
    "(a product, plan, policy or topic). Keep the customer's intent exactly: do not answer, do not add "
    "facts, conditions or questions they did not ask. If the latest message is already standalone, "
    "return it unchanged. Reply with the query only, on one line, without quotes."
)
MAX_TURNS = 4
TURN_CHARS = 500
MAX_QUERY_CHARS = 300


@dataclass(frozen=True)
class Rewrite:
    query: str
    usage: Usage | None
    ms: int
    model: str | None = None  # V6: the model that answered and whether it was a fallback
    route: str = "primary"


def _clean(text: str) -> str | None:
    line = next((ln.strip() for ln in text.strip().splitlines() if ln.strip()), "")
    line = line.strip().strip("\"'“”‘’").strip()
    if line.lower().startswith(("query:", "search query:")):
        line = line.split(":", 1)[1].strip()
    return line if 3 <= len(line) <= MAX_QUERY_CHARS else None


async def rewrite_query(
    provider: ProviderAdapter,
    model: ModelInfo,
    history: list[tuple[str, str]],
    message: str,
    *,
    max_tokens: int = 80,
    max_turns: int = MAX_TURNS,
) -> Rewrite | None:
    """A standalone query, or None when the call fails or the output isn't usable (callers fall back)."""
    turns = history[-max_turns:]
    transcript = "\n".join(
        f"{'Customer' if role == 'user' else 'Assistant'}: {escape_untrusted(text[:TURN_CHARS])}"
        for role, text in turns
    )
    started = time.perf_counter()
    try:
        result = await provider.complete(
            ChatRequest(
                model=model.id,
                messages=[
                    ChatMessage("system", INSTRUCTIONS),
                    ChatMessage(
                        "user",
                        f"Earlier conversation:\n{transcript}\n\n"
                        f"Latest message: {escape_untrusted(message[:TURN_CHARS])}",
                    ),
                ],
                max_tokens=max_tokens,
                temperature=0,
                reasoning_effort=model.reasoning_effort if model.reasoning else None,
                task="rewrite",
            )
        )
    except Exception:
        return None
    query = _clean(result.text)
    if query is None:
        return None
    ms = round((time.perf_counter() - started) * 1000)
    return Rewrite(query, result.usage, ms, model=result.model, route=result.route)
