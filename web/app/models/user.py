from fastapi_users_db_sqlalchemy import SQLAlchemyBaseUserTableUUID
from fastapi_users_db_sqlalchemy.access_token import SQLAlchemyBaseAccessTokenTableUUID

from app.db import Base


class User(SQLAlchemyBaseUserTableUUID, Base):
    """E-mail, password hash and flags come from fastapi-users. Quotas arrive in W5."""

    __tablename__ = "user"


class AccessToken(SQLAlchemyBaseAccessTokenTableUUID, Base):
    """One row per login session (the cookie holds the token)."""

    __tablename__ = "access_token"
