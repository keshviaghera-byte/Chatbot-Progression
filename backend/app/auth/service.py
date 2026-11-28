"""User registration, login and server-side sessions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin.ids import DEFAULT_ORG_ID
from app.core.errors import AppError
from app.core.security import (
    hash_password,
    hash_token,
    needs_rehash,
    new_session_token,
    verify_password,
)
from app.db.models import AuthSession, Membership, User

# Sliding renewal is written at most this often, to avoid a DB write on every request.
RENEW_INTERVAL = timedelta(hours=1)


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def register(
    db: AsyncSession, email: str, password: str, *, role: str = "customer", role_source: str = "signup"
) -> User:
    """Create a user and their membership in one transaction. Public sign-up always uses the defaults;
    only the CLI passes `role="admin"` (docs/v2-architecture.md §4.1)."""
    user = User(email=normalize_email(email), password_hash=hash_password(password))
    db.add(user)
    try:
        await db.flush()
        db.add(
            Membership(user_id=user.id, organization_id=DEFAULT_ORG_ID, role=role, role_source=role_source)
        )
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError("email_taken", "An account with this email already exists.", status_code=409) from None
    await db.refresh(user)
    return user


def account_disabled() -> AppError:
    return AppError("account_disabled", "This account has been disabled.", status_code=403)


async def authenticate(db: AsyncSession, email: str, password: str) -> User:
    user = await db.scalar(select(User).where(User.email == normalize_email(email)))
    if not verify_password(user.password_hash if user else None, password) or user is None:
        raise AppError("invalid_credentials", "Incorrect email or password.", status_code=401)
    # Checked only after the password, so the response doesn't reveal that a disabled account exists.
    if user.disabled_at is not None:
        raise account_disabled()
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        await db.commit()
    return user


async def create_session(db: AsyncSession, user: User, ttl: timedelta) -> str:
    """Create a session and return the raw token (to be set as the cookie; never stored)."""
    token = new_session_token()
    now = _now()
    db.add(AuthSession(token_hash=hash_token(token), user_id=user.id, expires_at=now + ttl, last_seen_at=now))
    await db.commit()
    return token


async def resolve_session(db: AsyncSession, token: str, ttl: timedelta) -> tuple[User, bool] | None:
    """Return (user, renewed) for a valid token, or None. Expired sessions are deleted."""
    row = (
        await db.execute(
            select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(AuthSession.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        return None
    session, user = row
    now = _now()
    if user.disabled_at is not None:
        # Sessions are deleted when an account is disabled; this guards anything created in between.
        await db.delete(session)
        await db.commit()
        return None
    if session.expires_at <= now:
        await db.delete(session)
        await db.commit()
        return None
    renewed = False
    if now - session.last_seen_at >= RENEW_INTERVAL:
        session.last_seen_at = now
        session.expires_at = now + ttl
        await db.commit()
        renewed = True
    return user, renewed


async def delete_session(db: AsyncSession, token: str) -> None:
    await db.execute(delete(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    await db.commit()
