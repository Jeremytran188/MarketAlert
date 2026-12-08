from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
import os
from statistics import quantiles
from time import perf_counter, process_time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, insert, select

from app.db import sessions
from app.models import Alert, Destination, Event, Outbox, User
from app.providers.base import ClosedCandle, Market, from_ms
from app.security import encrypt
from app.services.alert_engine import apply_batch, positions
from app.workers.fence import Fence
from app.workers.notifications import claim, dispatch


pytestmark = pytest.mark.skipif(os.environ.get("RUN_PILOT_BENCHMARK") != "1",
                               reason="Set RUN_PILOT_BENCHMARK=1 for the synthetic 100-account benchmark")


def percentiles(samples):
    values = quantiles(samples, n=100, method="inclusive")
    return {f"p{p}": round(values[p - 1] * 1000, 2) for p in (50, 95, 99)}


async def test_one_hundred_accounts_and_ten_thousand_alerts(postgres):
    by_market = defaultdict(list)
    slot = 300_000
    activated = from_ms(slot) + timedelta(seconds=1)
    for owner in range(100):
        user_id = uuid4()
        for index in range(100):
            kind = "spot" if index < 90 else "usdm_perpetual"
            # Each account has 90 shared streams and 10 alerts on its own dedicated stream.
            symbol = f"PILOT{index:02}USDT" if index < 90 else f"PRIVATE{owner:02}USDT"
            market = Market("binance", kind, symbol, "1m")
            by_market[market].append({**market.to_dict(), "stream_key": market.key,
                                      "user_id": user_id, "target_price": Decimal(100), "condition": "CLOSE_BELOW",
                                      "frequency": "ONCE", "activated_at": activated})
    owners = [row["user_id"] for row in next(iter(by_market.values()))]
    async with sessions().begin() as db:
        db.add_all(User(id=owner, normalized_email=f"pilot{index}@example.test",
                        password_hash="fixture-only", timezone="Australia/Brisbane")
                   for index, owner in enumerate(owners))
        await db.flush()
        for index, owner in enumerate(owners):
            destination = Destination(id=uuid4(), user_id=owner, revision=1, status="ACTIVE")
            encrypt(destination, f"https://discord.com/api/webhooks/{index + 100000000000000000}/" + "a" * 50)
            db.add(destination)
        for rows in by_market.values():
            await db.execute(insert(Alert), rows)

    fence = Fence()
    await fence.start()
    candle_times, dispatch_times = [], []
    total_started, total_cpu = perf_counter(), process_time()
    for market in by_market:
        active = await positions(market)
        baseline = ClosedCandle(market, slot - 60_000, slot, *(Decimal(110),) * 4, "exchange_closed_flag")
        closing = ClosedCandle(market, slot, slot + 60_000, *(Decimal(90),) * 4, "exchange_closed_flag")
        started = perf_counter()
        await apply_batch(fence, market, [(baseline, False), (closing, False)], active)
        candle_times.append(perf_counter() - started)
        await apply_batch(fence, market, [(closing, False)], active)

    async with sessions()() as db:
        assert await db.scalar(select(func.count()).select_from(Event)) == 10_000
        assert await db.scalar(select(func.count()).select_from(Outbox)) == 10_000

    first_wave = set()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"id": "555"}))) as client:
        for _ in range(100):
            started = perf_counter()
            leased = await claim(fence)
            assert leased is not None
            async with sessions()() as db:
                outbox = await db.get(Outbox, leased.id)
            first_wave.add(outbox.user_id)
            await dispatch(fence, client, leased)
            dispatch_times.append(perf_counter() - started)
    assert len(first_wave) == 100
    async with sessions()() as db:
        assert await db.scalar(select(func.count()).select_from(Outbox).where(Outbox.status == "SENT")) == 100
    print(f"100 accounts / 10,000 alerts, {len(by_market)} streams, 10,000 unique events, 100 owners in first delivery wave. "
          f"Candle transaction ms={percentiles(candle_times)}; mock claim-to-ack ms={percentiles(dispatch_times)}; "
          f"elapsed={perf_counter() - total_started:.2f}s; runner CPU={process_time() - total_cpu:.2f}s")
