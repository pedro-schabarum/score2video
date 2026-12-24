"""Admin commands. Sign-up is closed, so users are created here:

    python -m app.cli create-user pedro@example.com [--superuser]
    python -m app.cli has-users      # exit 0 when there is at least one (for dev.sh)

The password is asked for (or read from S2V_NEW_PASSWORD, for scripts)."""

import argparse
import asyncio
import getpass
import os
import sys

from fastapi_users.exceptions import InvalidPasswordException, UserAlreadyExists
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase

from app.auth import UserCreate, UserManager
from app.config import get_settings
from app.db import make_engine, make_sessionmaker
from app.models import User


async def create_user(database_url: str, email: str, password: str, superuser: bool) -> User:
    engine = make_engine(database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            manager = UserManager(SQLAlchemyUserDatabase(session, User))
            return await manager.create(
                UserCreate(email=email, password=password, is_superuser=superuser)
            )
    finally:
        await engine.dispose()


async def count_users(database_url: str) -> int:
    from sqlalchemy import func, select

    engine = make_engine(database_url)
    try:
        async with make_sessionmaker(engine)() as session:
            return await session.scalar(select(func.count()).select_from(User)) or 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    cu = sub.add_parser("create-user", help="create a user (sign-up is closed)")
    cu.add_argument("email")
    cu.add_argument("--superuser", action="store_true")
    sub.add_parser("has-users", help="exit 0 if any user exists, 1 if none")
    args = parser.parse_args(argv)

    if args.command == "has-users":
        return 0 if asyncio.run(count_users(get_settings().database_url)) else 1

    if args.command == "create-user":
        password = os.environ.get("S2V_NEW_PASSWORD") or getpass.getpass("Senha: ")
        if len(password) < 8:
            print("a senha precisa de pelo menos 8 caracteres", file=sys.stderr)
            return 2
        try:
            user = asyncio.run(
                create_user(get_settings().database_url, args.email, password, args.superuser)
            )
        except UserAlreadyExists:
            print(f"já existe um usuário {args.email}", file=sys.stderr)
            return 1
        except InvalidPasswordException as e:
            print(e.reason, file=sys.stderr)
            return 2
        print(f"usuário {user.email} criado ({user.id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
