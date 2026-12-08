import asyncio
import base64
import os
from uuid import uuid4

from alembic import command
from alembic.config import Config
import asyncpg
import pytest
from sqlalchemy.engine import make_url

from app.config import settings
from app.db import auxiliary_engine, auxiliary_sessions, engine, sessions
from app.security import encryption_keys


@pytest.fixture
async def postgres(monkeypatch, tmp_path):
    test_url = os.environ.get("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Set TEST_DATABASE_URL to a PostgreSQL role that can create temporary databases")
    original = make_url(test_url)
    root = await asyncpg.connect(original.set(drivername="postgresql").render_as_string(hide_password=False))
    name = f"marketalert_test_{uuid4().hex}"
    key = tmp_path / "test-key"
    key.write_bytes(base64.b64encode(bytes(range(32))))
    monkeypatch.setenv("DATABASE_URL", original.set(drivername="postgresql+asyncpg", database=name)
                       .render_as_string(hide_password=False))
    monkeypatch.setenv("APP_ORIGIN", "http://localhost:5173")
    monkeypatch.setenv("WEBHOOK_ENCRYPTION_KEY_FILE", str(key))
    monkeypatch.setenv("ENABLED_MARKETS", "binance:spot,binance:usdm_perpetual,bybit:spot,bybit:usdt_perpetual")
    for cached in (settings, engine, sessions, auxiliary_engine, auxiliary_sessions, encryption_keys):
        cached.cache_clear()
    await root.execute(f'CREATE DATABASE "{name}"')
    try:
        await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
        yield
    finally:
        await engine().dispose()
        await auxiliary_engine().dispose()
        for cached in (settings, engine, sessions, auxiliary_engine, auxiliary_sessions, encryption_keys):
            cached.cache_clear()
        await root.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        await root.close()
