import os
from functools import cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url


def database_url() -> URL:
    value = os.environ.get("DATABASE_URL")
    if not value:
        raise RuntimeError("Set DATABASE_URL to a postgresql+psycopg connection URL.")
    url = make_url(value)
    if url.drivername in {"postgres", "postgresql"}:
        return url.set(drivername="postgresql+psycopg")
    if url.drivername != "postgresql+psycopg":
        raise RuntimeError("DATABASE_URL must use the postgresql+psycopg driver.")
    return url


@cache
def get_engine() -> Engine:
    return create_engine(database_url(), pool_pre_ping=True)
