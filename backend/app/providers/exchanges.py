import asyncio
from contextlib import asynccontextmanager, suppress
from decimal import Decimal
from itertools import count
import json

import httpx
from websockets.asyncio.client import connect

from .base import INTERVALS, ClosedCandle, InstrumentInfo, Market, MarketError


class Budget:
    def __init__(self, interval: float):
        self.interval = interval
        self.next_slot = 0.0
        self.blocked_until = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        clock = asyncio.get_running_loop().time
        async with self.lock:
            while delay := max(self.next_slot, self.blocked_until) - clock():
                if delay <= 0:
                    break
                await asyncio.sleep(delay)
            self.next_slot = clock() + self.interval

    def throttle(self, seconds: float):
        self.blocked_until = max(self.blocked_until, asyncio.get_running_loop().time() + seconds)


def candle(market, opened, closed, values, finality, provider_event_ms=None):
    return ClosedCandle(market, int(opened), int(closed), *(Decimal(v) for v in values), finality,
                        provider_event_ms=provider_event_ms)


class PublicAdapter:
    topics_per_request = 20

    def __init__(self, client, budget, connection_budget):
        self.client: httpx.AsyncClient = client
        self.budget = budget
        self.connection_budget = connection_budget

    async def get(self, path, **params):
        await self.budget.wait()
        try:
            response = await self.client.get(f"{self.rest_url}{path}", params=params)
            if response.status_code in {418, 429}:
                delay = response.headers.get("Retry-After", "60")
                seconds = float(delay) if delay.isdecimal() and len(delay) <= 9 else 60
                self.budget.throttle(max(1, seconds))
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError):
            raise MarketError("provider_unavailable", "The exchange did not return market data.", 503) from None

    @asynccontextmanager
    async def connect_market(self):
        await self.connection_budget.wait()
        async with connect(self.ws_url, open_timeout=10, max_queue=64, proxy=None) as socket:
            connection = MarketSocket(self, socket)
            heartbeat = asyncio.create_task(connection.ping()) if self.provider == "bybit" else None
            try:
                yield connection
            finally:
                if heartbeat:
                    heartbeat.cancel()
                    with suppress(asyncio.CancelledError):
                        await heartbeat


class MarketSocket:
    """A single receiver handles subscriptions, heartbeat replies and candles."""

    def __init__(self, adapter, socket):
        self.adapter, self.socket = adapter, socket
        self.topics = {}
        self.lookup = {}
        self.waiting = {}
        self.sequence = count(1)
        self.pong = True
        self.control_budget = Budget(0.25)

    async def request(self, action, topics):
        size = self.adapter.topics_per_request
        topics = sorted(topics)
        for off in range(0, len(topics), size):
            await self.control_budget.wait()
            request_id = next(self.sequence)
            reply = asyncio.get_running_loop().create_future()
            self.waiting[request_id] = reply
            try:
                await self.socket.send(json.dumps(self.adapter.control(action, topics[off:off+size], request_id)))
                if not await asyncio.wait_for(reply, timeout=10):
                    raise ConnectionError("Exchange rejected a market subscription change")
            finally:
                self.waiting.pop(request_id, None)

    async def replace(self, markets):
        wanted = {self.adapter.topic(market): market for market in markets}
        removed = self.topics.keys() - wanted.keys()
        added = wanted.keys() - self.topics.keys()
        self.lookup = {self.adapter.lookup_key(market): market for market in markets}
        await self.request("unsubscribe", removed)
        await self.request("subscribe", added)
        self.topics = wanted

    async def __aiter__(self):
        async for raw in self.socket:
            message = json.loads(raw)
            if self.adapter.provider == "bybit" and (message.get("op") == "pong" or (
                message.get("op") == "ping" and message.get("ret_msg") == "pong"
            )):
                self.pong = True
            ack = self.adapter.acknowledgement(message)
            if ack:
                request_id, accepted = ack
                reply = self.waiting.get(request_id)
                if reply is not None and not reply.done():
                    reply.set_result(accepted)
                continue
            for candle in self.adapter.frames(message, self.lookup):
                yield candle

    async def ping(self):
        while True:
            await asyncio.sleep(20)
            if not self.pong:
                await self.socket.close(code=1011, reason="Bybit heartbeat timeout")
                return
            self.pong = False
            await self.socket.send('{"op":"ping"}')

class Binance(PublicAdapter):
    provider = "binance"
    intervals = {interval: interval for interval in INTERVALS}
    history_limit = 500

    def __init__(self, client, budget, connection_budget, *, futures=False):
        super().__init__(client, budget, connection_budget)
        self.futures = futures
        self.kind = "usdm_perpetual" if futures else "spot"
        self.rest_url = "https://fapi.binance.com" if futures else "https://api.binance.com"
        self.prefix = "/fapi/v1" if futures else "/api/v3"
        self.ws_url = "wss://fstream.binance.com/market/stream" if futures else "wss://stream.binance.com:9443/stream"

    async def list_instruments(self):
        data = await self.get(f"{self.prefix}/exchangeInfo")
        return [
            InstrumentInfo(row["symbol"], row["baseAsset"], row["quoteAsset"], row["status"] == "TRADING")
            for row in data["symbols"]
            if (row.get("contractType") == "PERPETUAL" and row.get("marginAsset") == "USDT"
                and row.get("quoteAsset") == "USDT" if self.futures else row.get("isSpotTradingAllowed") is True)
        ]

    async def server_time_ms(self):
        return int((await self.get(f"{self.prefix}/time"))["serverTime"])

    async def fetch_closed(self, market, start_ms, end_ms, server_ms):
        rows = await self.get(f"{self.prefix}/klines", symbol=market.instrument_id, interval=market.timeframe,
                              startTime=start_ms, endTime=end_ms - 1, limit=self.history_limit)
        return sorted((candle(market, row[0], int(row[6]) + 1, row[1:5], "server_time")
                       for row in rows if start_ms <= int(row[0]) < end_ms and int(row[6]) + 1 <= server_ms),
                      key=lambda bar: bar.open_ms)

    def normalize(self, message, markets):
        event = message.get("data", message)
        if event.get("e") == "serverShutdown":
            raise ConnectionError("Binance requested reconnection")
        kline = event.get("k")
        if not kline or kline.get("x") is not True:
            return None
        market = markets.get((kline["s"], kline["i"]))
        if market is None:
            return None
        return candle(market, kline["t"], kline["T"] + 1, [kline[key] for key in ("o", "h", "l", "c")],
                      "exchange_closed_flag", event.get("E"))

    def topic(self, market):
        return f"{market.instrument_id.lower()}@kline_{market.timeframe}"

    def lookup_key(self, market):
        return market.instrument_id, market.timeframe

    def control(self, action, topics, request_id):
        return {"method": action.upper(), "params": topics, "id": request_id}

    def acknowledgement(self, message):
        if isinstance(message.get("id"), int):
            return message["id"], "result" in message and message["result"] is None
        return None

    def frames(self, message, lookup):
        if result := self.normalize(message, lookup):
            yield result


class Bybit(PublicAdapter):
    provider = "bybit"
    rest_url = "https://api.bybit.com"
    intervals = dict(zip(INTERVALS, ("1", "3", "5", "15", "30", "60", "240", "D"), strict=True))
    history_limit = 500
    topics_per_request = 10

    def __init__(self, client, budget, connection_budget, *, linear=False):
        super().__init__(client, budget, connection_budget)
        self.category = "linear" if linear else "spot"
        self.kind = "usdt_perpetual" if linear else "spot"
        self.ws_url = f"wss://stream.bybit.com/v5/public/{self.category}"

    async def result(self, path, **params):
        data = await self.get(path, **params)
        if data.get("retCode") != 0:
            if data.get("retCode") in {10006, 10429}:
                self.budget.throttle(10)
            raise MarketError("provider_unavailable", "Bybit market data is currently unavailable.", 503)
        return data["result"]

    async def list_instruments(self):
        params = {"category": self.category}
        if self.category == "linear":
            params["limit"] = 1000
        instruments, cursors = [], set()
        while True:
            data = await self.result("/v5/market/instruments-info", **params)
            instruments.extend(
                InstrumentInfo(row["symbol"], row["baseCoin"], row["quoteCoin"], row["status"] == "Trading")
                for row in data["list"]
                if self.category == "spot" or (row.get("contractType") == "LinearPerpetual"
                                               and row.get("settleCoin") == row.get("quoteCoin") == "USDT"
                                               and not row.get("isPreListing"))
            )
            cursor = data.get("nextPageCursor")
            if not cursor or self.category == "spot":
                return instruments
            if cursor in cursors:
                raise MarketError("provider_unavailable", "Bybit instrument pagination stalled.", 503)
            cursors.add(cursor)
            params["cursor"] = cursor

    async def server_time_ms(self):
        return int((await self.result("/v5/market/time"))["timeNano"]) // 1_000_000

    async def fetch_closed(self, market, start_ms, end_ms, server_ms):
        data = await self.result("/v5/market/kline", category=self.category, symbol=market.instrument_id,
                                 interval=self.intervals[market.timeframe], start=start_ms, end=end_ms - 1,
                                 limit=self.history_limit)
        return sorted((candle(market, int(row[0]), int(row[0]) + market.interval_ms, row[1:5], "server_time")
                       for row in data["list"]
                       if start_ms <= int(row[0]) < end_ms and int(row[0]) + market.interval_ms <= server_ms),
                      key=lambda bar: bar.open_ms)

    def normalize(self, message, markets):
        market = markets.get(message.get("topic"))
        if not market:
            return
        for kline in message["data"]:
            if kline.get("confirm") is True:
                yield candle(market, kline["start"], kline["end"] + 1,
                             [kline[key] for key in ("open", "high", "low", "close")],
                             "exchange_closed_flag", message.get("ts"))

    def topic(self, market):
        return f"kline.{self.intervals[market.timeframe]}.{market.instrument_id}"

    lookup_key = topic

    def control(self, action, topics, request_id):
        return {"op": action, "args": topics, "req_id": str(request_id)}

    def acknowledgement(self, message):
        request_id = message.get("req_id")
        if message.get("op") in {"subscribe", "unsubscribe"} and request_id and str(request_id).isdecimal():
            return int(request_id), message.get("success") is True
        return None

    frames = normalize
