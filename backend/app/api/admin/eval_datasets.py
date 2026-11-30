"""Admin-made test sets (V3.5): questions with answer keys over the live knowledge base.

Same fields as the Kartivo set (docs/eval/kartivo/dataset.yaml), so the same scoring applies. Each case is
checked against the live documents (`dataset_problems`): an evidence quote that no longer appears in its
expected document would score a correct answer as a miss, so problems are shown next to the case and
block running the set. Import and export use the Kartivo YAML format.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

import yaml
from fastapi import APIRouter, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.admin.audit import record
from app.admin.ids import DEFAULT_ORG_ID
from app.api.deps import AdminUser, DbSession
from app.core.errors import AppError
from app.db.models import Document, EvalCase, EvalDataset, EvalRun
from app.evaluation.dataset import TAGS
from app.evaluation.live import dataset_problems, live_documents_filter

router = APIRouter(prefix="/eval-datasets")

KEY = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_CASES = 500


class DatasetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)


class DatasetPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)


class TurnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class CaseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=1, max_length=2000)
    answerable: bool = True
    expected_sources: list[str] = Field(default_factory=list, max_length=20)
    evidence: list[str] = Field(default_factory=list, max_length=20)
    expected_facts: list[str] = Field(default_factory=list, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=len(TAGS))
    history: list[TurnIn] = Field(default_factory=list, max_length=10)

    @field_validator("key")
    @classmethod
    def _key(cls, v: str) -> str:
        if not KEY.match(v):
            raise ValueError("use lowercase letters, digits and dashes, e.g. refund-window-shoes")
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        if unknown := set(v) - TAGS:
            raise ValueError(f"unknown tags {sorted(unknown)}")
        return sorted(set(v))

    @field_validator("expected_sources", "evidence", "expected_facts")
    @classmethod
    def _texts(cls, v: list[str]) -> list[str]:
        return [s.strip() for s in v if s and s.strip()]


def _case_out(c: EvalCase) -> dict[str, Any]:
    return {
        "key": c.key,
        "question": c.question,
        "answerable": c.answerable,
        "expected_sources": c.expected_sources,
        "evidence": c.evidence,
        "expected_facts": c.expected_facts,
        "tags": c.tags,
        "history": c.history,
        "updated_at": c.updated_at,
    }


async def _dataset(db, dataset_id: uuid.UUID) -> EvalDataset:
    ds = await db.get(EvalDataset, dataset_id)
    if ds is None or ds.organization_id != DEFAULT_ORG_ID:
        raise AppError("not_found", "Test set not found.", status_code=404)
    return ds


async def _case(db, dataset_id: uuid.UUID, key: str) -> EvalCase:
    c = await db.scalar(select(EvalCase).where(EvalCase.dataset_id == dataset_id, EvalCase.key == key))
    if c is None:
        raise AppError("not_found", "Question not found.", status_code=404)
    return c


def _problems_by_case(problems: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for p in problems:
        key, _, message = p.partition(": ")
        out.setdefault(key, []).append(message)
    return out


@router.get("")
async def list_datasets(_: AdminUser, db: DbSession) -> dict[str, Any]:
    counts = dict(
        (await db.execute(select(EvalCase.dataset_id, func.count()).group_by(EvalCase.dataset_id))).all()
    )
    rows = await db.scalars(
        select(EvalDataset).where(EvalDataset.organization_id == DEFAULT_ORG_ID).order_by(EvalDataset.name)
    )
    return {
        "items": [
            {
                "id": str(d.id),
                "name": d.name,
                "description": d.description,
                "case_count": counts.get(d.id, 0),
                "updated_at": d.updated_at,
            }
            for d in rows
        ]
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_dataset(body: DatasetIn, admin: AdminUser, db: DbSession) -> dict[str, Any]:
    ds = EvalDataset(
        organization_id=DEFAULT_ORG_ID,
        name=body.name.strip(),
        description=body.description,
        created_by=admin.id,
    )
    db.add(ds)
    try:
        await db.flush()
    except IntegrityError:
        raise AppError("name_taken", "A test set with this name already exists.", status_code=409) from None
    await record(db, "eval_dataset.create", admin.id, "eval_dataset", ds.id, {"name": ds.name})
    await db.commit()
    return {"id": str(ds.id), "name": ds.name, "description": ds.description, "case_count": 0}


@router.get("/{dataset_id}")
async def get_dataset(dataset_id: uuid.UUID, _: AdminUser, db: DbSession) -> dict[str, Any]:
    ds = await _dataset(db, dataset_id)
    cases = list(
        await db.scalars(select(EvalCase).where(EvalCase.dataset_id == ds.id).order_by(EvalCase.key))
    )
    problems = await dataset_problems(db, ds.id)
    documents = list(
        await db.scalars(select(Document.title).where(*live_documents_filter()).order_by(Document.title))
    )
    return {
        "id": str(ds.id),
        "name": ds.name,
        "description": ds.description,
        "cases": [_case_out(c) for c in cases],
        "problems": _problems_by_case(problems),
        "documents": documents,
        "tags": sorted(TAGS),
    }


@router.patch("/{dataset_id}")
async def update_dataset(
    dataset_id: uuid.UUID, body: DatasetPatch, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    ds = await _dataset(db, dataset_id)
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    for k, v in changes.items():
        setattr(ds, k, v.strip() if k == "name" else v)
    try:
        await db.flush()
    except IntegrityError:
        raise AppError("name_taken", "A test set with this name already exists.", status_code=409) from None
    await record(db, "eval_dataset.update", admin.id, "eval_dataset", ds.id, {"fields": sorted(changes)})
    await db.commit()
    return {"id": str(ds.id), "name": ds.name, "description": ds.description}


@router.delete("/{dataset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_dataset(dataset_id: uuid.UUID, admin: AdminUser, db: DbSession) -> Response:
    ds = await _dataset(db, dataset_id)
    active = await db.scalar(
        select(func.count())
        .select_from(EvalRun)
        .where(EvalRun.dataset_key == str(ds.id), EvalRun.status.in_(("queued", "running", "cancelling")))
    )
    if active:
        raise AppError("eval_active", "An evaluation of this test set is running.", status_code=409)
    await db.delete(ds)
    await record(db, "eval_dataset.delete", admin.id, "eval_dataset", dataset_id, {"name": ds.name})
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ cases


def _apply(c: EvalCase, body: CaseIn) -> None:
    c.key = body.key
    c.question = body.question.strip()
    c.answerable = body.answerable
    c.expected_sources = [] if not body.answerable else body.expected_sources
    c.evidence = [] if not body.answerable else body.evidence
    c.expected_facts = body.expected_facts
    c.tags = body.tags
    c.history = [t.model_dump() for t in body.history]


async def _case_count(db, dataset_id: uuid.UUID) -> int:
    return (
        await db.scalar(select(func.count()).select_from(EvalCase).where(EvalCase.dataset_id == dataset_id))
        or 0
    )


@router.post("/{dataset_id}/cases", status_code=status.HTTP_201_CREATED)
async def add_case(dataset_id: uuid.UUID, body: CaseIn, admin: AdminUser, db: DbSession) -> dict[str, Any]:
    ds = await _dataset(db, dataset_id)
    if await _case_count(db, ds.id) >= MAX_CASES:
        raise AppError(
            "too_many_cases", f"A test set can have at most {MAX_CASES} questions.", status_code=409
        )
    c = EvalCase(dataset_id=ds.id)
    _apply(c, body)
    db.add(c)
    try:
        await db.flush()
    except IntegrityError:
        raise AppError(
            "key_taken", f"A question with the id {body.key!r} already exists.", status_code=409
        ) from None
    await record(db, "eval_case.create", admin.id, "eval_dataset", ds.id, {"key": c.key})
    await db.commit()
    await db.refresh(c)
    return _case_out(c)


@router.put("/{dataset_id}/cases/{key}")
async def update_case(
    dataset_id: uuid.UUID, key: str, body: CaseIn, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    ds = await _dataset(db, dataset_id)
    c = await _case(db, ds.id, key)
    _apply(c, body)
    try:
        await db.flush()
    except IntegrityError:
        raise AppError(
            "key_taken", f"A question with the id {body.key!r} already exists.", status_code=409
        ) from None
    await record(db, "eval_case.update", admin.id, "eval_dataset", ds.id, {"key": c.key})
    await db.commit()
    await db.refresh(c)
    return _case_out(c)


@router.delete("/{dataset_id}/cases/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_case(dataset_id: uuid.UUID, key: str, admin: AdminUser, db: DbSession) -> Response:
    ds = await _dataset(db, dataset_id)
    await db.execute(delete(EvalCase).where(EvalCase.dataset_id == ds.id, EvalCase.key == key))
    await record(db, "eval_case.delete", admin.id, "eval_dataset", ds.id, {"key": key})
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ YAML import / export


@router.get("/{dataset_id}/export")
async def export_dataset(dataset_id: uuid.UUID, _: AdminUser, db: DbSession) -> PlainTextResponse:
    ds = await _dataset(db, dataset_id)
    cases = list(
        await db.scalars(select(EvalCase).where(EvalCase.dataset_id == ds.id).order_by(EvalCase.key))
    )
    doc = {
        "name": ds.name,
        "description": ds.description,
        "cases": [
            {k: v for k, v in _case_out(c).items() if k != "updated_at" and v not in ([], None)}
            for c in cases
        ],
    }
    for c in doc["cases"]:
        c["id"] = c.pop("key")
    slug = re.sub(r"[^a-z0-9]+", "-", ds.name.lower()).strip("-") or "test-set"
    return PlainTextResponse(
        yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=110),
        media_type="application/x-yaml",
        headers={"Content-Disposition": f'attachment; filename="{slug}.yaml"'},
    )


class ImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    yaml: str = Field(min_length=1, max_length=2_000_000)
    replace: bool = False


@router.post("/{dataset_id}/import")
async def import_dataset(
    dataset_id: uuid.UUID, body: ImportIn, admin: AdminUser, db: DbSession
) -> dict[str, Any]:
    """Add (or with `replace`, replace all) questions from YAML in the Kartivo dataset format."""
    ds = await _dataset(db, dataset_id)
    try:
        raw = yaml.safe_load(body.yaml)
    except yaml.YAMLError as exc:
        raise AppError("invalid_yaml", f"This isn't valid YAML: {exc}", status_code=422) from None
    items = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise AppError("invalid_yaml", "Expected a list of cases (or a 'cases:' list).", status_code=422)
    parsed: list[CaseIn] = []
    errors: list[str] = []
    for n, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append(f"case {n}: not a mapping")
            continue
        item = {**item}
        item.setdefault("key", item.pop("id", None))
        item.pop("standalone", None)  # Kartivo-only field
        for k in ("expected_sources", "evidence", "expected_facts"):  # YAML yes/no -> text (see dataset.py)
            if isinstance(item.get(k), list):
                item[k] = [str(v) if not isinstance(v, str) else v for v in item[k]]
        try:
            parsed.append(CaseIn.model_validate(item))
        except ValidationError as exc:
            errors.append(f"case {item.get('key') or n}: {exc.errors()[0]['msg']}")
    if errors:
        raise AppError(
            "invalid_cases",
            "Some cases can't be imported.",
            status_code=422,
            details={"problems": errors[:50]},
        )
    if body.replace:
        await db.execute(delete(EvalCase).where(EvalCase.dataset_id == ds.id))
        existing: dict[str, EvalCase] = {}
    else:
        existing = {c.key: c for c in await db.scalars(select(EvalCase).where(EvalCase.dataset_id == ds.id))}
    added = updated = 0
    for case in parsed:
        row = existing.get(case.key)
        if row is None:
            row = EvalCase(dataset_id=ds.id)
            db.add(row)
            added += 1
        else:
            updated += 1
        _apply(row, case)
    await db.flush()
    if await _case_count(db, ds.id) > MAX_CASES:
        await db.rollback()
        raise AppError(
            "too_many_cases", f"A test set can have at most {MAX_CASES} questions.", status_code=409
        )
    await record(
        db, "eval_dataset.import", admin.id, "eval_dataset", ds.id, {"added": added, "updated": updated}
    )
    await db.commit()
    return {"added": added, "updated": updated}
