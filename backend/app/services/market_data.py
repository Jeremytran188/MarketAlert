import asyncio
from collections import defaultdict
from contextlib import suppress
import logging
import random
from time import monotonic, time

from sqlalchemy import select

from ..db import sessions
from ..models import Alert, User
from ..providers.base import Market, MarketError
from .alert_engine import positions, set_status
from .base_errors import feed_error
from .recovery import CandleBuffer, UnresolvedGap, recover


logger = logging.getLogger("marketalert.feeds")
STALE_GRACE_MS = 75_000
SHARD_SIZE = 20


class Consumer:
    def __init__(self, fence, adapter, registry, market):
        self.fence, self.adapter, self.registry, self.market = fence, adapter, registry, market
        self.buffer = CandleBuffer(asyncio.Queue(maxsize=64), {})
        self.changed = asyncio.Event()

    async def validate_listing(self):
        items = await self.registry.instruments((self.market.provider, self.market.market_type),
                                                symbol=self.market.instrument_id)
        info = items.get(self.market.instrument_id)
        if info is None or not info.active:
            raise MarketError("unavailable_instrument", "The instrument is no longer trading.")

    async def wait(self, timeout):
        incoming = asyncio.create_task(self.buffer.queue.get())
        changed = asyncio.create_task(self.changed.wait())
        try:
            done, _ = await asyncio.wait({incoming, changed}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if incoming in done:
                self.buffer.add(incoming.result())
            if changed in done:
                self.changed.clear()
            return not done or changed in done
        finally:
            for task in (incoming, changed):
                if not task.done():
                    task.cancel()
            await asyncio.gather(incoming, changed, return_exceptions=True)

    async def run(self):
        market = self.market
        await set_status(self.fence, market, "INITIALIZING")
        authority = True
        listed_until = 0.0
        feed_status = "INITIALIZING"
        while True:
            try:
                if monotonic() >= listed_until:
                    await self.validate_listing()
                    listed_until = monotonic() + 900
                current = await positions(market)
                remaining = await recover(self.fence, self.adapter, market, current, self.buffer,
                                          authoritative=authority)
                stamp = int(time() * 1000)
                earliest = min((p.next_open for p in remaining.values()), default=market.opening_at(stamp))
                due = earliest + market.interval_ms + STALE_GRACE_MS
                if stamp >= due:
                    raise UnresolvedGap("The expected candle is overdue")
                if feed_status != "LIVE":
                    await set_status(self.fence, market, "LIVE")
                    feed_status = "LIVE"
                timeout = max(0.25, min((due - stamp) / 1000, listed_until - monotonic()))
                authority = await self.wait(timeout)
            except (MarketError, UnresolvedGap) as error:
                detail = str(error) if isinstance(error, UnresolvedGap) or error.code == "unavailable_instrument" else (
                    "Exchange recovery is temporarily unavailable.")
                await set_status(self.fence, market, "DEGRADED", detail)
                feed_status = "DEGRADED"
                if self.buffer.final and len(self.buffer.final) > 100:
                    raise
                await asyncio.sleep(5 + random.random() * 5)
                authority = True


class Shard:
    def __init__(self, fence, registry, adapter):
        self.fence, self.registry, self.adapter = fence, registry, adapter
        self.members = set()
        self.consumers = {}
        self.membership = asyncio.Event()
        self.task = None

    async def stop(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        self.task = None
        self.consumers = {}

    async def update(self, keys, changed):
        if self.task and self.task.done():
            self.task.result()
        membership_changed = self.members != keys
        self.members = keys
        if not keys:
            await self.stop()
            return
        if self.task is None:
            self.task = asyncio.create_task(self.run())
        if membership_changed:
            self.membership.set()
        for key in changed & keys:
            if key in self.consumers:
                self.consumers[key].changed.set()

    async def read(self, source):
        async for candle in source:
            consumer = self.consumers.get(candle.market.key)
            if consumer is None:
                continue
            try:
                consumer.buffer.queue.put_nowait(candle)
            except asyncio.QueueFull:
                raise UnresolvedGap("Live candle queue filled; recovering from the durable cursor") from None
        raise ConnectionError("Market connection closed")

    async def subscribe_current(self, source, tasks):
        wanted = set(self.members)
        added = wanted - self.consumers.keys()
        removed = self.consumers.keys() - wanted
        retired = []
        for key in removed:
            del self.consumers[key]
            task = tasks.pop(key)
            task.cancel()
            retired.append(task)
        for task in retired:
            with suppress(asyncio.CancelledError):
                await task
        for key in added:
            self.consumers[key] = Consumer(self.fence, self.adapter, self.registry, Market.from_key(key))
        await source.replace([self.consumers[key].market for key in sorted(wanted)])
        for key in added:
            tasks[key] = asyncio.create_task(self.consumers[key].run())

    async def connected(self, source):
        tasks = {}
        receiver = asyncio.create_task(self.read(source))
        try:
            self.membership.clear()
            await self.subscribe_current(source, tasks)
            while True:
                change = asyncio.create_task(self.membership.wait())
                try:
                    done, _ = await asyncio.wait([receiver, change, *tasks.values()],
                                                 return_when=asyncio.FIRST_COMPLETED)
                    for task in done - {change}:
                        task.result()
                        raise ConnectionError("Market consumer stopped")
                finally:
                    change.cancel()
                    with suppress(asyncio.CancelledError):
                        await change
                self.membership.clear()
                await self.subscribe_current(source, tasks)
        finally:
            all_tasks = [receiver, *tasks.values()]
            for task in all_tasks:
                task.cancel()
            for result in await asyncio.gather(*all_tasks, return_exceptions=True):
                if isinstance(result, Exception) and not feed_error(result):
                    raise result
            self.consumers = {}

    async def run(self):
        failures = 0
        while True:
            started = monotonic()
            reason = "closed"
            try:
                async with asyncio.timeout(23 * 3600 + 45 * 60 + random.random() * 300):
                    async with self.adapter.connect_market() as source:
                        await self.connected(source)
            except Exception as error:
                if not feed_error(error):
                    raise
                reason = type(error).__name__
            markets = [Market.from_key(key) for key in sorted(self.members)]
            logger.info("market_reconnect provider=%s market=%s streams=%s reason=%s", self.adapter.provider,
                        self.adapter.kind, len(markets), reason)
            for market in markets:
                await set_status(self.fence, market, "OFFLINE", "Market connection interrupted; recovering.",
                                 reconnect=True)
            failures = 0 if monotonic() - started > 60 else min(failures + 1, 6)
            await asyncio.sleep(min(60, 2 ** failures) * random.uniform(0.75, 1.25))


class Manager:
    def __init__(self, fence, registry):
        self.fence, self.registry = fence, registry
        self.shards = defaultdict(list)
        self.previous = {}

    async def reconcile(self):
        async with sessions()() as db:
            rows = (await db.execute(select(Alert.stream_key, Alert.id, Alert.revision).join(
                User, User.id == Alert.user_id).where(Alert.status == "ACTIVE", User.status == "ACTIVE"))).all()
        current = defaultdict(set)
        for key, alert_id, revision in rows:
            current[key].add((alert_id, revision))
        changed = {key for key, revisions in current.items() if self.previous.get(key) != revisions}
        disabled = {key for key in current if tuple(key.split("/")[:2]) not in self.registry.enabled}
        for key in changed & disabled:
            await set_status(self.fence, Market.from_key(key), "DEGRADED", "This market is disabled in this deployment.")
        grouped = defaultdict(set)
        for key in current.keys() - disabled:
            grouped[tuple(key.split("/")[:2])].add(key)
        for adapter_key in grouped.keys() | self.shards.keys():
            wanted = grouped[adapter_key]
            shards = self.shards[adapter_key]
            assignments = [shard.members & wanted for shard in shards]
            assigned = set().union(*assignments)
            for key in sorted(wanted - assigned):
                target = next((i for i, members in enumerate(assignments) if len(members) < SHARD_SIZE), None)
                if target is None:
                    shards.append(Shard(self.fence, self.registry, self.registry.adapter(adapter_key)))
                    assignments.append(set())
                    target = len(assignments) - 1
                assignments[target].add(key)
            for shard, keys in zip(shards, assignments, strict=True):
                await shard.update(keys, changed)
        self.previous = current

    async def run(self, hint):
        try:
            while True:
                hint.clear()
                await self.reconcile()
                with suppress(TimeoutError):
                    await asyncio.wait_for(hint.wait(), timeout=5)
        finally:
            await asyncio.gather(*(shard.stop() for group in self.shards.values() for shard in group),
                                 return_exceptions=True)
