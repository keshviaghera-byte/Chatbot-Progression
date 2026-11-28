"""Register / login / logout / me."""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Request, Response, status

from app.admin.orgs import sync_env_admins
from app.api.deps import (
    AppSettings,
    CurrentUser,
    DbSession,
    Runtime,
    clear_session_cookie,
    set_session_cookie,
)
from app.auth import service
from app.core.errors import AppError
from app.schemas.auth import Credentials, UserOut

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(
    body: Credentials,
    request: Request,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    runtime: Runtime,
) -> UserOut:
    request.app.state.register_limiter.check(f"register:{_client_ip(request)}")
    if not runtime.registration_open:
        raise AppError("registration_closed", "Sign-up is currently closed.", status_code=403)
    # ADMIN_EMAILS accounts are created only by the setup command, so nobody can take one first.
    if service.normalize_email(body.email) in settings.admin_email_set:
        raise AppError(
            "email_reserved",
            "This account must be created by the administrator setup.",
            status_code=403,
        )
    user = await service.register(db, body.email, body.password)
    token = await service.create_session(db, user, timedelta(days=settings.session_ttl_days))
    set_session_cookie(response, settings, token)
    return UserOut.from_user(user)


@router.post("/login", response_model=UserOut)
async def login(
    body: Credentials, request: Request, response: Response, db: DbSession, settings: AppSettings
) -> UserOut:
    request.app.state.login_limiter.check(
        f"login:{_client_ip(request)}:{body.email.lower()}", "Too many sign-in attempts. Please wait."
    )
    user = await service.authenticate(db, body.email, body.password)
    if await sync_env_admins(db, settings.admin_email_set, only_user_id=user.id):
        await db.refresh(user, ["membership"])
    token = await service.create_session(db, user, timedelta(days=settings.session_ttl_days))
    set_session_cookie(response, settings, token)
    return UserOut.from_user(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, db: DbSession, settings: AppSettings) -> None:
    token = request.cookies.get(settings.session_cookie_name)
    if token:
        await service.delete_session(db, token)
    clear_session_cookie(response, settings)


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser) -> UserOut:
    return UserOut.from_user(user)
