"""Admin-made test sets over the live knowledge base (V3.5): their cases and the documents they check against.

Kept free of the app factory so the admin API can import it (app/evaluation/run.py imports app.main).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Document, DocumentChunk, EvalCase
from app.evaluation.dataset import Case, Turn, match_key, validate_against


def case_from_row(c: EvalCase) -> Case:
    return Case(
        id=c.key,
        question=c.question,
        answerable=c.answerable,
        expected_sources=tuple(c.expected_sources),
        evidence=tuple(c.evidence),
        expected_facts=tuple(c.expected_facts),
        tags=frozenset(c.tags),
        history=tuple(Turn(t["role"], t["content"]) for t in c.history),
        evidence_keys=tuple(match_key(e) for e in c.evidence),
    )


def live_documents_filter():
    return (
        Document.kind == "knowledge_base",
        Document.enabled.is_(True),
        Document.indexed_at.is_not(None),
    )


async def live_sources(db: AsyncSession) -> dict[str, str]:
    """{title: match_key(all chunk text)} of the live, enabled, indexed knowledge-base documents."""
    rows = (
        await db.execute(
            select(Document.title, DocumentChunk.text)
            .join(DocumentChunk, DocumentChunk.document_id == Document.id)
            .where(*live_documents_filter())
            .order_by(Document.title, DocumentChunk.ordinal)
        )
    ).all()
    texts: dict[str, list[str]] = {}
    for title, text in rows:
        texts.setdefault(title, []).append(text)
    return {t: match_key("\n".join(parts)) for t, parts in texts.items()}


async def dataset_cases(db: AsyncSession, dataset_id: uuid.UUID) -> list[Case]:
    rows = await db.scalars(select(EvalCase).where(EvalCase.dataset_id == dataset_id).order_by(EvalCase.key))
    return [case_from_row(c) for c in rows]


async def dataset_problems(db: AsyncSession, dataset_id: uuid.UUID) -> list[str]:
    """What would make this set's scores meaningless, checked against the live documents right now."""
    return validate_against(
        await dataset_cases(db, dataset_id), await live_sources(db), require_standalone=False
    )
