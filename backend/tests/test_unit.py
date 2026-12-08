import asyncio
from contextlib import suppress
from decimal import Decimal
import json

import httpx
from fastapi import HTTPException
import pytest

from app.providers.base import INTERVALS, Market, MarketError
from app.providers.exchanges import Binance, Bybit, MarketSocket
from app.providers.registry import Registry
from app.schemas import AlertInput
from app.security import canonical_webhook
from app.services.discord import send
from app.services.rules import qualifies


@pytest.mark.parametrize(("rule", "previous", "current", "expected"), [
    ("CLOSE_BELOW", None, "1.9", True), ("CLOSE_ABOVE", None, "2.1", True),
    ("CROSSING_DOWN", "2.1", "1.9", True), ("CROSSING_DOWN", "1.9", "1.8", False),
    ("CROSSING_DOWN", "2", "1.9", True), ("CROSSING_UP", "2", "2.1", True),
    ("CROSSING_UP", "1.8", "2.1", True), ("CROSSING_UP", "1.8", "2", False),
    ("CROSSING_UP", None, "2.1", False), ("CLOSE_BELOW", None, "2.000", False),
])
def test_close_rules(rule, previous, current, expected):
    assert qualifies(rule, Decimal("2"), Decimal(current), Decimal(previous) if previous else None) is expected


def test_decimal_validation():
    fields = dict(provider="binance", market_type="spot", instrument_id="BTCUSDT", timeframe="1m",
                  condition="CLOSE_ABOVE")
    assert AlertInput(**fields, target_price="0.000000000000000001").target_price == Decimal("0.000000000000000001")
    for price in (1.0, "NaN", "-2", "Infinity", "2e-8", "0"):
        with pytest.raises(ValueError):
            AlertInput(**fields, target_price=price)


def test_binance_finality_and_separate_markets():
    markets = [Market("binance", kind, "BTCUSDT", "1m") for kind in ("spot", "usdm_perpetual")]
    for i, market in enumerate(markets):
        adapter = Binance(None, None, None, futures=bool(i))
        kline = dict(s="BTCUSDT", i="1m", t=0, T=59_999, o="95090", h="95100", l="94700", c="95080", x=False)
        lookup = {("BTCUSDT", "1m"): market}
        assert adapter.normalize({"k": kline}, lookup) is None
        kline["x"] = True
        candle = adapter.normalize({"data": {"k": kline}}, lookup)
        assert candle.close_ms == 60_000
        assert candle.market == market
        assert not qualifies("CLOSE_BELOW", Decimal("95000"), candle.close)
    assert markets[0].key != markets[1].key


def test_bybit_finality():
    market = Market("bybit", "usdt_perpetual", "BTCUSDT", "15m")
    adapter = Bybit(None, None, None, linear=True)
    topic = "kline.15.BTCUSDT"
    raw = dict(start=0, end=INTERVALS["15m"] - 1, open="1", high="2", low="1", close="2", confirm=False)
    assert list(adapter.normalize({"topic": topic, "data": [raw]}, {topic: market})) == []
    closed = list(adapter.normalize({"topic": topic, "data": [{**raw, "confirm": True}]}, {topic: market}))
    assert closed[0].close == Decimal(2)
    assert closed[0].close_ms == INTERVALS["15m"]
    assert closed[0].market == market


@pytest.mark.parametrize(("alias", "provider", "kind", "code"), [
    ("BTCUSDT", None, None, "ambiguous_symbol"),
    ("UNKNOWN:BTCUSDT", None, None, "unsupported_provider"),
    ("OANDA:EURUSD", None, None, "disabled_market"),
    ("BINANCE:BTCUSDT.X", None, None, "ambiguous_suffix"),
    ("BINANCE:BTCUSDT.P", "binance", "spot", "market_conflict"),
])
def test_market_mapping_errors(alias, provider, kind, code):
    registry = Registry(None, "binance:spot")
    with pytest.raises(MarketError) as error:
        registry.identify(alias, provider, kind, None)
    assert error.value.code == code


def test_explicit_alias_routes():
    registry = Registry(None, "binance:spot")
    assert registry.identify("  binance:btcusdt  ", None, None, None)[0] == ("binance", "spot", "BTCUSDT")
    assert registry.identify("BINANCE:BTCUSDT.P", None, None, None)[0][1] == "usdm_perpetual"
    assert registry.identify("BYBIT:BTCUSDT.P", None, None, None)[0][1] == "usdt_perpetual"
    with pytest.raises(MarketError) as error:
        registry.adapter(("binance", "usdm_perpetual"))
    assert error.value.code == "disabled_market"


def test_webhook_destination_validation():
    good = "https://discord.com/api/webhooks/" + "1" * 18 + "/" + "a" * 50
    assert canonical_webhook(good) == good
    for bad in (good + "?wait=true", good + "#fragment", good.replace(".com", ".com.example.org"),
                good.replace(".com", ".com:443"), good.replace("discord.com", "discord.com@127.0.0.1"),
                good.replace("discord.com", "192.168.0.10"), good.replace("https", "http")):
        with pytest.raises(HTTPException):
            canonical_webhook(bad)


async def test_discord_retry_and_mentions():
    url = "https://discord.com/api/webhooks/111111111111111111/" + "a" * 50

    def fake(request):
        assert request.url.host == "discord.com"
        assert request.url.params["wait"] == "true"
        assert b'"allowed_mentions":{"parse":[]}' in request.content
        return httpx.Response(429, json={"retry_after": 1.75, "global": True}, headers={"Retry-After": "2"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as client:
        result = await send(client, url, "@everyone")
    assert result.status == "RETRY"
    assert result.retry_seconds == 2
    assert result.global_limit


async def test_discord_redirect_is_permanent():
    url = "https://discord.com/api/webhooks/111111111111111111/" + "a" * 50
    requests = []

    def fake(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "https://example.test"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake), follow_redirects=True) as client:
        result = await send(client, url, "test")
    assert result.status == "FAILED"
    assert len(requests) == 1


@pytest.mark.parametrize("adapter_type", [Binance, Bybit])
async def test_multiplexed_membership_preserves_other_topics(adapter_type):
    class Socket:
        def __init__(self):
            self.commands = []
            self.frames = asyncio.Queue()

        async def send(self, raw):
            command = json.loads(raw)
            self.commands.append(command)
            if "id" in command:
                reply = {"id": command["id"], "result": None}
            else:
                reply = {"req_id": command["req_id"], "op": command["op"], "success": True}
            await self.frames.put(json.dumps(reply))

        def __aiter__(self):
            return self

        async def __anext__(self):
            return await self.frames.get()

    adapter = adapter_type(None, None, None)
    socket = Socket()
    subscription = MarketSocket(adapter, socket)
    btc, eth = [Market(adapter.provider, "spot", symbol, "1m") for symbol in ("BTCUSDT", "ETHUSDT")]
    reader = asyncio.create_task(anext(aiter(subscription)))
    try:
        await subscription.replace([btc, eth])
        await subscription.replace([eth])
        price = {"open": "1", "high": "2", "low": "1", "close": "2"}
        if adapter_type is Binance:
            frame = {"data": {"k": dict(s="ETHUSDT", i="1m", t=0, T=59_999, o="1", h="2", l="1", c="2", x=True)}}
            assert socket.commands[1]["params"] == [adapter.topic(btc)]
        else:
            frame = {"topic": adapter.topic(eth), "data": [{**price, "start": 0, "end": 59_999, "confirm": True}]}
            assert socket.commands[1]["args"] == [adapter.topic(btc)]
        await socket.frames.put(json.dumps(frame))
        assert (await asyncio.wait_for(reader, 1)).market == eth
        assert list(subscription.topics) == [adapter.topic(eth)]
    finally:
        reader.cancel()
        with suppress(asyncio.CancelledError):
            await reader
