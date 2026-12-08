import asyncio
from contextlib import asynccontextmanager, redirect_stdout, suppress
from datetime import timedelta
from decimal import Decimal
from io import StringIO

import asyncpg
import httpx
import pytest
from sqlalchemy import func, select, update

from app.config import settings
from app.cli import reset as issue_reset
from app.db import sessions
from app.main import app, lifespan
from app.models import Alert, Destination, Event, Invite, Outbox, StreamState, User, WorkerState, now
from app.providers.base import ClosedCandle, InstrumentInfo, Market, from_ms
from app.security import digest, encrypt, token
from app.services.alert_engine import apply_batch, positions
from app.services.market_data import Manager
from app.services.recovery import CandleBuffer, UnresolvedGap, recover
from app.workers.fence import Fence, FenceLost
from app.workers.monitor import LOCK_ID, run as run_worker
from app.workers.notifications import claim, dispatch

MARKET = Market("binance", "spot", "BTCUSDT", "1m")
ORIGIN = "http://localhost:5173"
BASE = ORIGIN + "/api/v1"
INTERVAL = MARKET.interval_ms
WEBHOOK_IDS = ("111111111111111111", "222222222222222222", "333333333333333333")
PASSWORD = "long-test-password-42"


class Exchange:
    provider = "binance"
    kind = "spot"
    intervals = {"1m": "1m"}
    history_limit = 2

    def __init__(self, bars=(), server_ms=0):
        self.bars = {bar.open_ms: bar for bar in bars}
        self.clock = server_ms
        self.requests = []

    async def list_instruments(self):
        return [InstrumentInfo("BTCUSDT", "BTC", "USDT", True)]

    async def server_time_ms(self):
        return self.clock

    async def fetch_closed(self, market, start_ms, end_ms, server_ms):
        self.requests.append((start_ms, end_ms))
        return [bar for bar in self.bars.values() if start_ms <= bar.open_ms < end_ms and bar.close_ms <= server_ms]


def closed(open_ms, price, market=MARKET):
    value = Decimal(price)
    return ClosedCandle(market, open_ms, open_ms + market.interval_ms, value, value, value, value, "exchange_closed_flag")


def webhook(index):
    return f"https://discord.com/api/webhooks/{WEBHOOK_IDS[index]}/" + chr(97 + index) * 50


async def registration(client, email):
    invite = token()
    async with sessions().begin() as db:
        db.add(Invite(token_hash=digest(invite), expires_at=now() + timedelta(hours=1)))
    response = await client.post("/auth/register", json={"email": email, "password": PASSWORD, "invite": invite})
    assert response.status_code == 201, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response.json()


async def add_alert(owner, activated_at, *, market=MARKET, frequency="RECURRING", rule="CROSSING_DOWN"):
    async with sessions().begin() as db:
        alert = Alert(user_id=owner, stream_key=market.key, target_price=Decimal("95000"), condition=rule,
                      frequency=frequency, activated_at=activated_at, **market.to_dict())
        db.add(alert)
        await db.flush()
        return alert.id


async def test_private_api_and_discord_delivery(postgres):
    transport = httpx.ASGITransport(app=app)
    async with lifespan(app), httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": ORIGIN}) as a, (
        httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": ORIGIN})
    ) as b:
        app.state.registry.adapters[("binance", "spot")] = Exchange()
        first = await registration(a, "first@example.test")
        second = await registration(b, "second@example.test")
        assert (await a.get("/admin/health")).status_code == 403
        assert (await a.post("/auth/logout", headers={"X-CSRF-Token": "wrong"})).status_code == 403
        blocked = await a.put("/settings/discord", json={"webhook_url": webhook(0)}, headers={"Origin": "https://bad.example"})
        assert blocked.status_code == 403
        unchecked = await a.put("/settings/discord", json={"webhook_url": webhook(0) + "?expose=0"})
        assert unchecked.status_code == 422 and webhook(0) not in unchecked.text
        for index, client in enumerate((a, b)):
            result = await client.put("/settings/discord", json={"webhook_url": webhook(index)})
            assert result.status_code == 200 and webhook(index) not in result.text
            assert (await client.get("/settings/discord")).json()["configured"]
        mapped = await a.post("/markets/resolve", json={"chart_symbol": "BINANCE:BTCUSDT", "timeframe": "1m"})
        assert mapped.json()["instrument_id"] == "BTCUSDT"
        wrong = await a.post("/markets/resolve", json={"chart_symbol": "BINANCE:BTCUSDT.P", "provider": "binance",
                                                      "market_type": "spot", "timeframe": "1m"})
        assert wrong.status_code == 422
        payload = {**MARKET.to_dict(), "chart_symbol": "BINANCE:BTCUSDT", "target_price": "95000",
                   "frequency": "ONCE", "condition": "CROSSING_DOWN"}
        created = [await client.post("/alerts", json=payload) for client in (a, b)]
        assert all(item.status_code == 201 for item in created), [item.text for item in created]
        alert_id = created[0].json()["id"]
        assert (await b.get(f"/alerts/{alert_id}")).status_code == 404
        assert (await b.post(f"/alerts/{alert_id}/pause")).status_code == 404
        assert (await a.get("/summary")).json()["active"] == 1

        fence = Fence()
        await fence.start()
        manager = Manager(fence, app.state.registry)
        for group in manager.shards.values():
            assert not group
        # Run the candle path with synthetic closed bars, independent of an exchange and the dashboard.
        initial = await positions(MARKET)
        assert len(initial) == 2
        opened = next(iter(initial.values())).next_open
        assert all(item.next_open == opened for item in initial.values())
        bars = [closed(opened, "95100"), closed(opened + INTERVAL, "94850")]
        await apply_batch(fence, MARKET, [(bar, False) for bar in bars], initial)
        restarted = Fence()
        await restarted.start()
        async with sessions().begin() as db:
            with pytest.raises(FenceLost):
                await fence.check(db)
        await apply_batch(restarted, MARKET, [(bar, False) for bar in bars], initial)
        histories = [(await client.get("/events")).json()["items"] for client in (a, b)]
        assert all(len(history) == 1 for history in histories)
        event_id = histories[0][0]["id"]
        assert histories[0][0]["actual_close"] == "94850"
        assert (await b.post(f"/events/{event_id}/retry")).status_code == 404
        assert (await a.get(f"/alerts/{alert_id}")).json()["status"] == "TRIGGERED"

        # A rotation cancels only its owner's old destination. An explicit retry adopts the new revision.
        assert (await a.put("/settings/discord", json={"webhook_url": webhook(2)})).status_code == 200
        assert (await a.get("/events")).json()["items"][0]["delivery"] == "CANCELLED"
        assert (await b.get("/events")).json()["items"][0]["delivery"] == "PENDING"
        assert (await a.post(f"/events/{event_id}/retry")).status_code == 202
        sent = {}

        def discord(request):
            key = request.url.path.split("/")[-2]
            sent[key] = request.content
            return httpx.Response(200, json={"id": "555"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(discord)) as discord_client:
            for _ in range(2):
                item = await claim(restarted)
                assert item is not None
                await dispatch(restarted, discord_client, item)
        assert set(sent) == set(WEBHOOK_IDS[1:])
        assert event_id.encode() in sent[WEBHOOK_IDS[2]]
        assert b"94850" in sent[WEBHOOK_IDS[1]]
        assert (await a.get("/events")).json()["items"][0]["delivery"] == "SENT"
        assert (await a.post(f"/alerts/{alert_id}/rearm")).json()["revision"] == 2
        assert (await a.post(f"/alerts/{alert_id}/pause")).json()["status"] == "PAUSED"
        assert (await a.post(f"/alerts/{alert_id}/resume")).json()["revision"] == 3
        assert (await a.patch(f"/alerts/{alert_id}", json={"label": "Edited"})).json()["revision"] == 4
        assert (await a.request("DELETE", "/me", json={"password": PASSWORD})).status_code == 200
        assert (await a.get("/alerts")).status_code == 401
        assert (await b.get("/me")).json()["id"] == second["id"]
        assert first["id"] != second["id"]


async def test_recovery_continuity_and_late_join(postgres):
    async with sessions().begin() as db:
        user = User(normalized_email="pilot@example.test", password_hash="unused", timezone="Australia/Brisbane")
        db.add(user)
        await db.flush()
        owner = user.id
    fence = Fence()
    await fence.start()
    first = await add_alert(owner, from_ms(INTERVAL + 1000))
    bars = [closed(i * INTERVAL, price) for i, price in enumerate(("96000", "95800", "94700", "94800", "94900"))]
    adapter = Exchange([bars[0], bars[1], bars[3]], 4 * INTERVAL + 3000)
    buffered = CandleBuffer(asyncio.Queue(), {bars[3].open_ms: bars[3]})
    with pytest.raises(UnresolvedGap):
        await recover(fence, adapter, MARKET, await positions(MARKET), buffered)
    async with sessions()() as db:
        alert = await db.get(Alert, first)
        assert alert.cursor_open_ms == bars[1].open_ms
        assert await db.scalar(select(func.count()).select_from(Event)) == 0

    adapter.bars[bars[2].open_ms] = bars[2]
    await recover(fence, adapter, MARKET, await positions(MARKET), buffered)
    late = await add_alert(owner, from_ms(2 * INTERVAL + 1000))
    await recover(fence, adapter, MARKET, await positions(MARKET), CandleBuffer(asyncio.Queue(), {}))
    async with sessions()() as db:
        events = (await db.scalars(select(Event))).all()
        assert {event.alert_id for event in events} == {first, late}
        assert all(event.recovered and event.candle_open_time_ms == bars[2].open_ms for event in events)
    assert all(end - start <= 2 * INTERVAL for start, end in adapter.requests)


async def test_expired_delivery_lease_and_429(postgres):
    async with sessions().begin() as db:
        user = User(normalized_email="lease@example.test", password_hash="unused", timezone="Australia/Brisbane")
        db.add(user)
        await db.flush()
        owner = user.id
        destination = Destination(user_id=owner, status="ACTIVE")
        db.add(destination)
        await db.flush()
        encrypt(destination, webhook(0))
    await add_alert(owner, from_ms(INTERVAL + 1000), rule="CLOSE_BELOW")
    fence = Fence()
    await fence.start()
    await apply_batch(fence, MARKET, [(closed(0, "95100"), False), (closed(INTERVAL, "94850"), False)],
                      await positions(MARKET))
    abandoned = await claim(fence)
    assert abandoned and await claim(fence) is None
    abandoned_at = now() - timedelta(seconds=1)
    async with sessions().begin() as db:
        await db.execute(update(Outbox).where(Outbox.id == abandoned.id).values(lease_until=abandoned_at))
    recovered = await claim(fence)
    assert recovered and recovered.id == abandoned.id and recovered.token != abandoned.token
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(429, json={"retry_after": 12}))) as client:
        before = now()
        await dispatch(fence, client, recovered)
    async with sessions()() as db:
        item = await db.get(Outbox, recovered.id)
        assert item.status == "RETRY" and item.attempt_count == 2
        assert item.next_attempt_at >= before + timedelta(seconds=12)
    assert await claim(fence) is None


async def test_login_webhook_test_revocation_and_reset(postgres):
    async with lifespan(app), httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE,
                                                headers={"Origin": ORIGIN}) as client:
        await registration(client, "person@example.test")
        result = await client.put("/settings/discord", json={"webhook_url": webhook(0)})
        assert result.status_code == 200
        original_http = app.state.client
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"id": "555"}))) as fake:
            app.state.client = fake
            result = await client.post("/notifications/test")
            assert result.status_code == 200 and result.json()["status"] == "SENT", result.text
        app.state.client = original_http
        assert "delivered" in (await client.get("/settings/discord")).json()["last_test_result"]
        assert (await client.post("/auth/logout")).status_code == 200
        assert (await client.get("/me")).status_code == 401
        reset = await client.post("/auth/reset/request", json={"email": "absent@example.test"})
        assert reset.status_code == 200
        output = StringIO()
        with redirect_stdout(output):
            await issue_reset("person@example.test")
        body = {"token": output.getvalue().strip(), "password": "long-replacement-password"}
        result = await client.post("/auth/reset/confirm", json=body)
        assert result.status_code == 200, result.text
        assert (await client.post("/auth/reset/confirm", json=body)).status_code == 422
        assert (await client.post("/auth/login", json={"email": "person@example.test", "password": PASSWORD})).status_code == 401
        good = await client.post("/auth/login", json={"email": "person@example.test", "password": body["password"]})
        assert good.status_code == 200


async def test_worker_holds_singleton_lock_and_stops_on_loss(postgres):
    dsn = settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    control = await asyncpg.connect(dsn)
    task = asyncio.create_task(run_worker())
    try:
        async with asyncio.timeout(5):
            while True:
                async with sessions()() as db:
                    row = await db.get(WorkerState, 1)
                if row is not None:
                    break
                await asyncio.sleep(0.02)
        assert await control.fetchval("SELECT pg_try_advisory_lock($1::bigint)", LOCK_ID) is False
        pid = await control.fetchval("""
            SELECT pid FROM pg_locks
            WHERE locktype = 'advisory' AND granted AND objsubid = 1
              AND classid::bigint = ($1::bigint >> 32)
              AND objid::bigint = ($1::bigint & 4294967295)
        """, LOCK_ID)
        assert pid and await control.fetchval("SELECT pg_terminate_backend($1)", pid)
        with pytest.raises((RuntimeError, asyncpg.PostgresError, asyncpg.InterfaceError)):
            await asyncio.wait_for(task, timeout=5)
        assert await control.fetchval("SELECT pg_try_advisory_lock($1::bigint)", LOCK_ID) is True
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError, RuntimeError, asyncpg.PostgresError, asyncpg.InterfaceError):
            await task
        await control.close()


async def test_manager_multiplexes_accounts_and_keeps_monitoring_after_pause(postgres):
    slot = MARKET.opening_at(int(now().timestamp() * 1000)) - INTERVAL

    class Source:
        def __init__(self):
            self.queue = asyncio.Queue()
            self.requests = []

        async def replace(self, markets):
            self.requests.append(markets)

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.queue.get()

    class StreamExchange(Exchange):
        def __init__(self):
            super().__init__([closed(slot - INTERVAL, "95100")], slot + 1000)
            self.source = Source()
            self.connections = 0

        @asynccontextmanager
        async def connect_market(self):
            self.connections += 1
            yield self.source

    async def wait_for_live():
        while True:
            async with sessions()() as db:
                row = await db.get(StreamState, MARKET.key)
                if row and row.status == "LIVE":
                    return
            await asyncio.sleep(0.02)

    async def wait_for_events(count):
        while True:
            async with sessions()() as db:
                events = (await db.scalars(select(Event))).all()
            if len(events) >= count:
                return events
            await asyncio.sleep(0.02)

    async with sessions().begin() as db:
        users = [User(normalized_email=f"stream{index}@example.test", password_hash="unused", timezone="UTC")
                 for index in range(2)]
        db.add_all(users)
        await db.flush()
    ids = [await add_alert(user.id, from_ms(slot + 1), rule="CLOSE_BELOW") for user in users]
    adapter = StreamExchange()
    fence = Fence()
    await fence.start()
    registry = RegistryFixture(adapter)
    manager = Manager(fence, registry)
    hint = asyncio.Event()
    running = asyncio.create_task(manager.run(hint))
    try:
        async with asyncio.timeout(5):
            await wait_for_live()
            assert adapter.connections == 1 and adapter.source.requests == [[MARKET]]
            await adapter.source.queue.put(closed(slot, "94850"))
            assert {event.alert_id for event in await wait_for_events(2)} == set(ids)
            async with sessions().begin() as db:
                await db.execute(update(Alert).where(Alert.id == ids[0]).values(status="PAUSED"))
            hint.set()
            await adapter.source.queue.put(closed(slot + INTERVAL, "94700"))
            events = await wait_for_events(3)
            assert [event.alert_id for event in events if event.candle_open_time_ms == slot + INTERVAL] == [ids[1]]
            assert adapter.connections == 1 and adapter.source.requests == [[MARKET]]
    finally:
        running.cancel()
        with suppress(asyncio.CancelledError):
            await running


class RegistryFixture:
    enabled = {("binance", "spot")}

    def __init__(self, adapter):
        self.exchange = adapter

    def adapter(self, key):
        assert key in self.enabled
        return self.exchange

    async def instruments(self, key, *, symbol):
        return {item.symbol: item for item in await self.adapter(key).list_instruments()}
