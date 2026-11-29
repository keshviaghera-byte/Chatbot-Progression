"""Rule-based context selection (app/retrieval/selection.py) and its use in select_evidence."""

from __future__ import annotations

import uuid

from app.retrieval.search import Candidate
from app.retrieval.selection import compress, content_words, mmr_order


def cand(text: str, rank: int, title: str = "Doc") -> Candidate:
    return Candidate("knowledge_base", uuid.uuid4(), title, text, None, None, rank=rank, score=0.7)


def test_content_words_drop_stopwords_and_keep_codes() -> None:
    assert content_words("What is the price of EL-PH-2210 at Kartivo?") == {"price", "el-ph-2210"}


def test_mmr_moves_a_near_copy_below_a_different_passage() -> None:
    a = cand("Refunds for UPI payments take one to two business days.", 1)
    a2 = cand("Refunds for UPI payments take one to two business days in most cases.", 2)
    b = cand("Cash on delivery refunds go to the wallet or a bank account.", 3)
    assert [c.rank for c in mmr_order([a, a2, b], 0.5)] == [1, 3, 2]
    assert [c.rank for c in mmr_order([a, a2, b], 1.0)] == [1, 2, 3]  # 1.0 = off


def test_compress_keeps_the_most_query_like_sentences_in_order() -> None:
    c = cand(
        "Welcome to the policy. Mobiles can be replaced within 7 days. Fashion has 30 days. "
        "Laptops are replaced within 7 days too. Contact support for help.",
        1,
    )
    out = compress(c, "Can I replace my laptop within 7 days?", keep=2)
    assert out.text == "Mobiles can be replaced within 7 days. … Laptops are replaced within 7 days too."
    assert out.title == c.title and out.rank == c.rank


def test_compress_leaves_short_or_unrelated_chunks_whole() -> None:
    short = cand("One sentence. Two sentences.", 1)
    assert compress(short, "anything", keep=3) is short
    unrelated = cand("Alpha beta. Gamma delta. Epsilon zeta. Eta theta.", 1)
    assert compress(unrelated, "refund window", keep=2) is unrelated
