"""Admin -> Tickets (V4 step 5): support tickets customers confirmed in chat. Status changes are audited."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select

from app.admin.audit import record
from app.api.deps import AdminUser, DbSession
from app.core.errors import AppError
from app.db.models import SupportTicket, User
from app.tools.tickets import TOPIC_TEXT

router = APIRouter()


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    reference: str
    topic: str
    topic_label: str = ""
    description: str
    order_number: str | None
    status: str
    user_email: str | None = None
    conversation_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class TicketPatch(BaseModel):
    status: Literal["open", "closed"]


def _out(ticket: SupportTicket, email: str | None) -> TicketOut:
    out = TicketOut.model_validate(ticket)
    out.topic_label = TOPIC_TEXT.get(ticket.topic, ticket.topic)
    out.user_email = email
    return out


@router.get("/tickets", response_model=list[TicketOut])
async def list_tickets(
    _: AdminUser,
    db: DbSession,
    status_filter: Annotated[Literal["open", "closed"] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[TicketOut]:
    stmt = (
        select(SupportTicket, User.email)
        .outerjoin(User, User.id == SupportTicket.user_id)
        .order_by(SupportTicket.created_at.desc(), SupportTicket.number.desc())
        .limit(limit)
    )
    if status_filter:
        stmt = stmt.where(SupportTicket.status == status_filter)
    return [_out(t, email) for t, email in (await db.execute(stmt)).all()]


@router.patch("/tickets/{ticket_id}", response_model=TicketOut)
async def update_ticket(
    ticket_id: uuid.UUID, body: TicketPatch, admin: AdminUser, db: DbSession
) -> TicketOut:
    ticket = await db.get(SupportTicket, ticket_id)
    if ticket is None:
        raise AppError("not_found", "Ticket not found.", status_code=404)
    if ticket.status != body.status:
        ticket.status = body.status
        await record(
            db,
            f"ticket.{'close' if body.status == 'closed' else 'reopen'}",
            admin.id,
            "support_ticket",
            ticket.id,
        )
        await db.commit()
        await db.refresh(ticket)
    email = await db.scalar(select(User.email).where(User.id == ticket.user_id)) if ticket.user_id else None
    return _out(ticket, email)
