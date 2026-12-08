import asyncio
from datetime import timedelta
import logging
import signal
from time import monotonic

import asyncpg
import httpx
from sqlalchemy import delete, select

from ..config import settings
from ..db import auxiliary_engine, engine, sessions
from ..models import AuditLog, Event, Invite, Outbox, PasswordReset, RateBucket, Session, StreamState, WorkerState, Alert, now
from ..providers.registry import Registry
from ..security import encryption_keys
from ..services.market_data import Manager
from .fence import Fence
from .notifications import deliver


logger = logging.getLogger("marketalert.worker")
LOCK_ID = 475859134726231370


async def prune(fence):
    async with sessions().begin() as db:
        await fence.check(db)
        instant = now()
        old_events = (select(Event.id).join(Outbox, Outbox.event_id == Event.id)
                      .where(Event.detected_at < instant - timedelta(days=settings().history_days),
                             Outbox.status.in_(["SENT", "CANCELLED"])).limit(1000))
        await db.execute(delete(Event).where(Event.id.in_(old_events)))
        for model, expiry, threshold in (
            (AuditLog, AuditLog.timestamp, instant - timedelta(days=30)),
            (Session, Session.expires_at, instant), (Invite, Invite.expires_at, instant),
            (PasswordReset, PasswordReset.expires_at, instant),
        ):
            expired = select(model.id).where(expiry < threshold).limit(2000)
            await db.execute(delete(model).where(model.id.in_(expired)))
        await db.execute(delete(RateBucket).where(RateBucket.key.in_(
            select(RateBucket.key).where(RateBucket.expires_at < instant).limit(5000))))
        await db.execute(delete(Alert).where(
            Alert.status == "DELETED", Alert.updated_at < instant - timedelta(days=settings().history_days),
            Alert.id.not_in(select(Event.alert_id))))
        await db.execute(delete(StreamState).where(
            StreamState.updated_at < instant - timedelta(days=7),
            StreamState.stream_key.not_in(select(Alert.stream_key).where(Alert.status == "ACTIVE"))))


async def maintain(connection, fence):
    last_retention = -3600
    while True:
        async with asyncio.timeout(7):
            await connection.fetchval("SELECT 1")
            async with sessions().begin() as db:
                row = await fence.check(db, exclusive=True)
                row.heartbeat_at = now()
        if monotonic() - last_retention >= 3600:
            async with asyncio.timeout(20):
                await prune(fence)
            last_retention = monotonic()
        await asyncio.sleep(3)


async def run():
    config = settings()
    encryption_keys()
    logging.basicConfig(level=config.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)
    hint = asyncio.Event()
    lost = asyncio.Event()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGTERM, stopping.set)
    except NotImplementedError:
        pass  # Windows development runs stop through the console.
    dsn = config.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    connection = await asyncpg.connect(dsn, timeout=10, command_timeout=7)
    try:
        if not await connection.fetchval("SELECT pg_try_advisory_lock($1::bigint)", LOCK_ID):
            raise RuntimeError("Another monitoring worker owns the advisory lock")
        connection.add_termination_listener(lambda _: lost.set())
        await connection.add_listener("marketalert_changes", lambda *_: hint.set())
        fence = Fence()
        await fence.start()
        logger.info("worker_ready")
        async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), follow_redirects=False,
                                     trust_env=False, limits=httpx.Limits(max_connections=24)) as client:
            manager = Manager(fence, Registry(client, config.enabled_markets))
            tasks = [asyncio.create_task(coro) for coro in
                     (manager.run(hint), deliver(fence, client), maintain(connection, fence), lost.wait(), stopping.wait())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
                if stopping.is_set():
                    return
                raise RuntimeError("Monitoring worker stopped or lost its lock")
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        await connection.close()
        await engine().dispose()
        await auxiliary_engine().dispose()


if __name__ == "__main__":
    asyncio.run(run())
