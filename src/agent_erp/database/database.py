"""SQLAlchemy engine and session management backed by AGENTERP_DATABASE_URL (PostgreSQL)."""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from agent_erp.config import database_url as config_database_url


def database_url() -> str:
    return config_database_url()


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(
        database_url(),
        pool_pre_ping=True,
    )


def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False, class_=Session)


def get_session() -> Iterator[Session]:
    factory = get_session_factory()
    with factory() as session:
        yield session
