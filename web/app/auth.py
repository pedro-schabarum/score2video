"""Login with e-mail and password (fastapi-users), session token in a cookie.

Sign-up is closed: users are created with `python -m app.cli create-user`."""

import uuid
from collections.abc import AsyncIterator

from fastapi import Depends, Request
from fastapi_users import BaseUserManager, FastAPIUsers, UUIDIDMixin, schemas
from fastapi_users.authentication import AuthenticationBackend, CookieTransport
from fastapi_users.authentication.strategy.db import AccessTokenDatabase, DatabaseStrategy
from fastapi_users_db_sqlalchemy import SQLAlchemyUserDatabase
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyAccessTokenDatabase
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_session
from app.models import AccessToken, User

COOKIE_NAME = "s2v_session"


class UserRead(schemas.BaseUser[uuid.UUID]):
    pass


class UserCreate(schemas.BaseUserCreate):
    pass


class UserUpdate(schemas.BaseUserUpdate):
    pass


class UserManager(UUIDIDMixin, BaseUserManager[User, uuid.UUID]):
    # Only used by the reset/verify flows, which are not exposed yet.
    @property
    def reset_password_token_secret(self) -> str:  # type: ignore[override]
        return get_settings().secret

    @property
    def verification_token_secret(self) -> str:  # type: ignore[override]
        return get_settings().secret


async def get_user_db(
    session: AsyncSession = Depends(get_session),
) -> AsyncIterator[SQLAlchemyUserDatabase]:
    yield SQLAlchemyUserDatabase(session, User)


async def get_user_manager(user_db=Depends(get_user_db)) -> AsyncIterator[UserManager]:
    yield UserManager(user_db)


async def get_access_token_db(
    session: AsyncSession = Depends(get_session),
) -> AsyncIterator[SQLAlchemyAccessTokenDatabase]:
    yield SQLAlchemyAccessTokenDatabase(session, AccessToken)


def get_database_strategy(
    request: Request,
    access_token_db: AccessTokenDatabase[AccessToken] = Depends(get_access_token_db),
) -> DatabaseStrategy:
    return DatabaseStrategy(
        access_token_db, lifetime_seconds=request.app.state.settings.session_ttl
    )


def make_backend(cookie_secure: bool, max_age: int) -> AuthenticationBackend:
    transport = CookieTransport(
        cookie_name=COOKIE_NAME,
        cookie_max_age=max_age,
        cookie_secure=cookie_secure,
        cookie_samesite="lax",
    )
    return AuthenticationBackend(
        name="cookie", transport=transport, get_strategy=get_database_strategy
    )


# The backend's cookie flags come from the settings at import time; tests and
# dev use the defaults (not secure, plain http).
backend = make_backend(get_settings().cookie_secure, get_settings().session_ttl)
fastapi_users = FastAPIUsers[User, uuid.UUID](get_user_manager, [backend])

current_user = fastapi_users.current_user(active=True)
optional_user = fastapi_users.current_user(active=True, optional=True)
# (user, token) or (None, None): logout needs the token to revoke it.
optional_user_token = fastapi_users.authenticator.current_user_token(optional=True)
