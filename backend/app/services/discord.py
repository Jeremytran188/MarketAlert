from dataclasses import dataclass
from datetime import UTC
import math
from zoneinfo import ZoneInfo

import httpx

from ..providers.base import from_ms


@dataclass(frozen=True)
class Delivery:
    status: str
    error: str | None = None
    message_id: str | None = None
    retry_seconds: float | None = None
    global_limit: bool = False
    bucket_seconds: float | None = None


def delay_value(value):
    try:
        delay = float(value)
        if math.isfinite(delay):
            return min(30 * 24 * 3600, max(0.0, delay))
    except (ValueError, TypeError, OverflowError):
        pass
    return None


async def send(client, url, content):
    try:
        reply = await client.post(url, params={"wait": "true"},
                                  json={"content": content, "allowed_mentions": {"parse": []}},
                                  follow_redirects=False)
    except httpx.HTTPError:
        return Delivery("RETRY", "Discord connection failed or timed out.")
    try:
        parsed = reply.json()
        data = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        data = {}
    if reply.status_code == 429:
        delays = [delay_value(raw) for raw in (data.get("retry_after"), reply.headers.get("Retry-After"),
                                               reply.headers.get("X-RateLimit-Reset-After"))]
        wait = max((delay for delay in delays if delay is not None), default=2.0)
        global_limit = (data.get("global") is True or reply.headers.get("X-RateLimit-Global") == "true"
                        or reply.headers.get("X-RateLimit-Scope") == "global")
        return Delivery("RETRY", "Discord rate limited delivery.", retry_seconds=max(0.25, wait),
                        global_limit=global_limit)
    if 200 <= reply.status_code < 300:
        message_id = data.get("id")
        bucket = delay_value(reply.headers.get("X-RateLimit-Reset-After")) if reply.headers.get("X-RateLimit-Remaining") == "0" else None
        return Delivery("SENT", message_id=message_id if isinstance(message_id, str) and message_id.isdecimal() else None,
                        bucket_seconds=bucket)
    if reply.status_code >= 500:
        return Delivery("RETRY", "Discord encountered a temporary error.")
    return Delivery("FAILED", f"Discord rejected the webhook (HTTP {reply.status_code}).")


def format_event(event, zone):
    snapshot = event.snapshot
    close_time = from_ms(event.candle_close_time_ms).astimezone(ZoneInfo(zone) if zone else UTC)
    close_stamp = f"{close_time.isoformat(timespec='seconds')} ({close_time.tzname()})"
    market = {"spot": "Spot", "usdm_perpetual": "USDⓈ-M Perpetual", "usdt_perpetual": "USDT Perpetual"}

    def literal(value):
        return str(value).replace("`", "′").replace("\n", " ").replace("\r", " ")

    rows = [f"**Confirmed {snapshot['condition'].replace('_', ' ').title()}**"]
    if snapshot["label"]:
        rows.append(f"Alert: `{literal(snapshot['label'])}`")
    provider = {"binance": "Binance", "bybit": "Bybit"}[snapshot["provider"]]
    rows.append(f"Market: {provider} {market[snapshot['market_type']]} · "
                f"{snapshot['instrument_id']} (last trade, UTC candles)")
    if snapshot["chart_symbol"]:
        rows.append(f"Chart identifier: {snapshot['chart_symbol']}")
    rows.extend((f"Timeframe: {snapshot['timeframe']}", f"Target: {snapshot['target_price']}"))
    if event.previous_close is not None:
        rows.append(f"Previous close: {event.previous_close:f}")
    rows.extend((f"Candle close: {event.actual_close:f}", f"Close time: {close_stamp}", f"Event ID: {event.id}"))
    if event.recovered:
        rows.append("Status: Delayed · Recovered candle")
    return "\n".join(rows)
