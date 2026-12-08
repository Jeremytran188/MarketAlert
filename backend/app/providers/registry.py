import asyncio
from datetime import timedelta
import re
from time import monotonic

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..db import advisory_transaction_lock, auxiliary_sessions
from ..models import Instrument, now
from .base import InstrumentInfo, Market, MarketError
from .exchanges import Binance, Budget, Bybit


SYMBOL = re.compile(r"[A-Z0-9]{2,48}", re.ASCII)
LEGACY_PREFIXES = {"COINBASE", "OKX", "OANDA"}
ALIASES = {
    ("BINANCE", ""): ("binance", "spot"),
    ("BINANCE", ".P"): ("binance", "usdm_perpetual"),
    ("BYBIT", ""): ("bybit", "spot"),
    ("BYBIT", ".P"): ("bybit", "usdt_perpetual"),
}
TTL = 900


class Registry:
    def __init__(self, client, enabled: str):
        binance_budget, bybit_budget = Budget(0.25), Budget(0.25)
        binance_connections, bybit_connections = Budget(0.5), Budget(0.5)
        adapters = [
            Binance(client, binance_budget, binance_connections),
            Binance(client, binance_budget, binance_connections, futures=True),
            Bybit(client, bybit_budget, bybit_connections),
            Bybit(client, bybit_budget, bybit_connections, linear=True),
        ]
        self.adapters = {(adapter.provider, adapter.kind): adapter for adapter in adapters}
        self.enabled = {tuple(part.strip().split(":")) for part in enabled.split(",") if part.strip()}
        if self.enabled - self.adapters.keys():
            raise ValueError("ENABLED_MARKETS contains an unknown provider or market type")
        self.cache = {}
        self.metadata_failed_until = {}
        self.locks = {key: asyncio.Lock() for key in self.adapters}

    def adapter(self, key):
        if key not in self.adapters:
            raise MarketError("unsupported_market", "This market is unsupported.")
        if key not in self.enabled:
            raise MarketError("disabled_market", "This market has not been enabled in this deployment.")
        return self.adapters[key]

    async def instruments(self, key, *, symbol=None):
        adapter = self.adapter(key)
        async with self.locks[key]:
            cached = self.cache.get(key)
            current = monotonic()
            if cached is None:
                async with auxiliary_sessions()() as db:
                    rows = (await db.scalars(select(Instrument).where(
                        Instrument.provider == key[0], Instrument.market_type == key[1],
                        Instrument.refreshed_at > now() - timedelta(seconds=TTL),
                    ))).all()
                if rows:
                    age = (now() - min(row.refreshed_at for row in rows)).total_seconds()
                    cached = (current - age, -1, {
                        row.instrument_id: InstrumentInfo(row.instrument_id, row.details["base"], row.details["quote"],
                                                           row.status == "TRADING")
                        for row in rows
                    })
                    self.cache[key] = cached
            if cached and current - cached[0] < TTL:
                if symbol is None or symbol in cached[2] or current - cached[1] < 15:
                    return cached[2]
            if current < self.metadata_failed_until.get(key, 0):
                raise MarketError("provider_unavailable", "Exchange instrument metadata is temporarily unavailable.", 503)
            try:
                raw = await adapter.list_instruments()
                if not raw:
                    raise ValueError("Empty instrument catalogue")
            except (MarketError, ValueError, TypeError, KeyError):
                self.metadata_failed_until[key] = current + 15
                raise MarketError("provider_unavailable", "Exchange instrument metadata is temporarily unavailable.", 503) from None
            catalogue = {item.symbol: item for item in raw}
            raw = list(catalogue.values())
            async with auxiliary_sessions().begin() as db:
                await advisory_transaction_lock(db, f"marketalert:metadata:{key[0]}:{key[1]}")
                existing = (await db.scalars(select(Instrument).where(
                    Instrument.provider == key[0], Instrument.market_type == key[1],
                ))).all()
                for item in existing:
                    if item.instrument_id not in catalogue:
                        await db.delete(item)
                stamp = now()
                for offset in range(0, len(raw), 400):
                    rows = [dict(provider=key[0], market_type=key[1], instrument_id=item.symbol,
                                 details={"base": item.base, "quote": item.quote},
                                 status="TRADING" if item.active else "UNAVAILABLE",
                                 supported_intervals=adapter.intervals, refreshed_at=stamp)
                            for item in raw[offset:offset + 400]]
                    stmt = insert(Instrument).values(rows)
                    await db.execute(stmt.on_conflict_do_update(
                        index_elements=["provider", "market_type", "instrument_id"],
                        set_={column: getattr(stmt.excluded, column) for column in
                              ("details", "status", "supported_intervals", "refreshed_at")}))
            self.cache[key] = (monotonic(), monotonic() if symbol and symbol not in catalogue else -1, catalogue)
            return catalogue

    def identify(self, chart_symbol, provider, kind, symbol):
        explicit = (provider, kind, symbol.strip().upper() if symbol else None)
        if chart_symbol:
            chart_symbol = chart_symbol.strip().upper()
            prefix, colon, instrument = chart_symbol.partition(":")
            if not colon:
                raise MarketError("ambiguous_symbol", "Use an exchange prefix or select a provider and market.")
            if prefix in LEGACY_PREFIXES:
                raise MarketError("disabled_market", "This provider is not implemented.")
            if prefix not in {"BINANCE", "BYBIT"}:
                raise MarketError("unsupported_provider", "This exchange prefix is unsupported.")
            native, dot, suffix = instrument.partition(".")
            key = ALIASES.get((prefix, dot + suffix))
            if key is None:
                raise MarketError("ambiguous_suffix", "This contract suffix is unsupported.")
            resolved = (*key, native)
            if any(value is not None and value != exact for value, exact in zip(explicit, resolved, strict=True)):
                raise MarketError("market_conflict", "The chart identifier conflicts with the selected market.")
            return resolved, chart_symbol
        if not all(explicit):
            raise MarketError("ambiguous_symbol", "Select a provider, market type and native instrument.")
        return explicit, None

    async def resolve(self, chart_symbol, provider, market_type, instrument_id, timeframe,
                      price_basis="last", candle_alignment="UTC"):
        if price_basis != "last" or candle_alignment != "UTC":
            raise MarketError("unsupported_candle", "Only standard UTC-aligned last-trade candles are supported.")
        (provider, kind, symbol), chart = self.identify(chart_symbol, provider, market_type, instrument_id)
        if not SYMBOL.fullmatch(symbol):
            raise MarketError("invalid_symbol", "The native instrument format is unsupported.")
        key = (provider, kind)
        adapter = self.adapter(key)
        if timeframe not in adapter.intervals:
            raise MarketError("unsupported_timeframe", "This timeframe is unsupported for the selected market.")
        item = (await self.instruments(key, symbol=symbol)).get(symbol)
        if item is None:
            raise MarketError("unknown_instrument", "The instrument is not listed for this market.")
        if not item.active:
            raise MarketError("unavailable_instrument", "The exchange is not trading this instrument.")
        return Market(*key, symbol, timeframe), chart, item

    def capabilities(self):
        return [dict(provider=key[0], market_type=key[1], enabled=key in self.enabled, implemented=True,
                     supported_intervals=list(adapter.intervals), requires_data_credentials=False)
                for key, adapter in self.adapters.items()]
