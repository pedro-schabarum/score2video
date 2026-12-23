"""Things the routes get from the app state (one place, so tests can swap them)."""

import redis
from fastapi import Request

from app.config import Settings
from app.services.storage import Storage


def get_storage(request: Request) -> Storage:
    return request.app.state.storage


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_redis(request: Request) -> redis.Redis:
    return request.app.state.redis
