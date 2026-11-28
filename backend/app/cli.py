"""Administration commands, run inside the api container (docs/v2-architecture.md §4.1).

  scripts/dev.ps1 create-admin owner@example.com      (prompts for a password)
  docker compose exec -T api python -m app.cli create-admin --email X --password-stdin < pw.txt
  docker compose exec api python -m app.cli set-role --email X --role customer

`create-admin` creates the account (or promotes an existing one). Accounts listed in ADMIN_EMAILS can
only be created this way, because public sign-up refuses them. Passwords are never taken as an argument.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import select

from app.admin.audit import record
from app.admin.ids import DEFAULT_ORG_ID
from app.admin.orgs import ensure_default_org
from app.admin.runtime import RuntimeSettings
from app.auth import service as auth_service
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.models import Membership, User
from app.db.session import Database
from app.providers.registry import ModelRegistry

MIN_PASSWORD = 8
MAX_PASSWORD = 128


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password for the admin account: ")
        if getpass.getpass("Repeat the password: ") != password:
            raise SystemExit("The passwords don't match.")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise SystemExit(f"The password must be {MIN_PASSWORD}-{MAX_PASSWORD} characters.")
    return password


async def create_admin(settings: Settings, email: str, *, password_stdin: bool) -> str:
    email = auth_service.normalize_email(email)
    source = "env" if email in settings.admin_email_set else "cli"
    db_handle = Database(settings)
    try:
        async with db_handle.sessionmaker() as db:
            registry = ModelRegistry.load(default_override=settings.default_model)
            await ensure_default_org(db, RuntimeSettings.seed(settings, registry))
            user = await db.scalar(select(User).where(User.email == email))
            if user is None:
                password = _read_password(password_stdin)
                try:
                    user = await auth_service.register(db, email, password, role="admin", role_source=source)
                except AppError as exc:
                    raise SystemExit(exc.message) from None
                await record(db, "admin.created_cli", None, "user", user.id, {"created": True})
                await db.commit()
                return f"Created admin {email}."
            membership = user.membership
            if membership is None:
                db.add(
                    Membership(
                        user_id=user.id, organization_id=DEFAULT_ORG_ID, role="admin", role_source=source
                    )
                )
            else:
                membership.role, membership.role_source = "admin", source
            await record(db, "admin.created_cli", None, "user", user.id, {"created": False})
            await db.commit()
            return f"{email} is now an admin."
    finally:
        await db_handle.dispose()


async def set_role(settings: Settings, email: str, role: str) -> str:
    email = auth_service.normalize_email(email)
    db_handle = Database(settings)
    try:
        async with db_handle.sessionmaker() as db:
            user = await db.scalar(select(User).where(User.email == email))
            if user is None or user.membership is None:
                raise SystemExit(f"No account for {email}.")
            if role == "customer" and email in settings.admin_email_set:
                raise SystemExit(f"{email} is listed in ADMIN_EMAILS; remove it there first.")
            before = user.membership.role
            user.membership.role, user.membership.role_source = role, "cli"
            await record(db, "user.role_change", None, "user", user.id, {"before": before, "after": role})
            await db.commit()
            return f"{email}: {before} -> {role}."
    finally:
        await db_handle.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin", help="create an admin account, or promote an existing one")
    p.add_argument("--email", required=True)
    p.add_argument("--password-stdin", action="store_true", help="read the password from stdin")
    p = sub.add_parser("set-role", help="change a user's role")
    p.add_argument("--email", required=True)
    p.add_argument("--role", required=True, choices=["admin", "customer"])
    args = parser.parse_args(argv)

    settings = get_settings()
    if args.command == "create-admin":
        print(asyncio.run(create_admin(settings, args.email, password_stdin=args.password_stdin)))
    else:
        print(asyncio.run(set_role(settings, args.email, args.role)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
