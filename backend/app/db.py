from functools import lru_cache

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .config import settings


@lru_cache
def engine():
    return create_async_engine(settings().database_url, pool_pre_ping=True, pool_size=10, max_overflow=5,
                               hide_parameters=True)


@lru_cache
def sessions():
    return async_sessionmaker(engine(), expire_on_commit=False)


@lru_cache
def auxiliary_engine():
    # Rate limits and metadata can run while an HTTP request owns a regular DB session.
    return create_async_engine(settings().database_url, pool_pre_ping=True, pool_size=4, max_overflow=2,
                               hide_parameters=True)


@lru_cache
def auxiliary_sessions():
    return async_sessionmaker(auxiliary_engine(), expire_on_commit=False)


async def notify(db):
    await db.execute(text("SELECT pg_notify('marketalert_changes', '')"))


async def advisory_transaction_lock(db, key: str):
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key})
