from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import AsyncContextManager, AsyncIterator, Protocol


MINUTE = 60_000
INTERVALS = {"1m": MINUTE, "3m": 3 * MINUTE, "5m": 5 * MINUTE, "15m": 15 * MINUTE,
             "30m": 30 * MINUTE, "1h": 60 * MINUTE, "4h": 240 * MINUTE, "1d": 1440 * MINUTE}


def from_ms(timestamp: int) -> datetime:
    seconds, millis = divmod(timestamp, 1000)
    return datetime.fromtimestamp(seconds, UTC).replace(microsecond=millis * 1000)


@dataclass(frozen=True, slots=True)
class Market:
    provider: str
    market_type: str
    instrument_id: str
    timeframe: str
    price_basis: str = "last"
    candle_alignment: str = "UTC"

    @property
    def key(self):
        return "/".join((self.provider, self.market_type, self.instrument_id, self.price_basis,
                         self.candle_alignment, self.timeframe))

    @property
    def interval_ms(self):
        return INTERVALS[self.timeframe]

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_key(cls, key):
        provider, kind, instrument, basis, alignment, timeframe = key.split("/")
        return cls(provider, kind, instrument, timeframe, basis, alignment)

    def opening_at(self, instant_ms: int):
        return instant_ms - instant_ms % self.interval_ms


@dataclass(frozen=True, slots=True)
class ClosedCandle:
    market: Market
    open_ms: int
    close_ms: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    finality: str
    received_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    provider_event_ms: int | None = None

    def __post_init__(self):
        if (self.market.opening_at(self.open_ms) != self.open_ms
                or self.close_ms != self.open_ms + self.market.interval_ms
                or any(not value.is_finite() or value <= 0 for value in (self.open, self.high, self.low, self.close))):
            raise ValueError("Invalid price or UTC candle boundaries")


@dataclass(frozen=True, slots=True)
class InstrumentInfo:
    symbol: str
    base: str
    quote: str
    active: bool


class Subscription(Protocol):
    async def replace(self, markets: list[Market]) -> None: ...
    def __aiter__(self) -> AsyncIterator[ClosedCandle]: ...


class Adapter(Protocol):
    provider: str
    kind: str
    intervals: dict[str, str]
    history_limit: int

    async def list_instruments(self) -> list[InstrumentInfo]: ...
    async def server_time_ms(self) -> int: ...
    async def fetch_closed(self, market: Market, start_ms: int, end_ms: int,
                           server_ms: int) -> list[ClosedCandle]: ...
    def connect_market(self) -> AsyncContextManager[Subscription]: ...


class MarketError(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        self.code = code
        self.status = status
        super().__init__(message)
