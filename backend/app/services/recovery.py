import asyncio
from dataclasses import dataclass

from .alert_engine import apply_batch


class UnresolvedGap(ConnectionError):
    pass


@dataclass
class CandleBuffer:
    queue: asyncio.Queue
    final: dict

    def drain(self):
        while not self.queue.empty():
            self.add(self.queue.get_nowait())

    def add(self, candle):
        self.final[candle.open_ms] = candle
        if len(self.final) > 128:
            raise UnresolvedGap("Live candle buffer reached capacity")

    def discard_before(self, open_ms):
        self.final = {key: candle for key, candle in self.final.items() if key >= open_ms}


async def recover(fence, adapter, market, selected, buffer, *, authoritative=True):
    if not selected:
        return selected
    interval = market.interval_ms
    first = min(position.next_open for position in selected.values())
    buffer.drain()
    buffer.discard_before(first)
    frontier = max(buffer.final, default=first - interval) + interval
    if authoritative or (buffer.final and first not in buffer.final):
        exchange_ms = await adapter.server_time_ms()
        # REST bars are eligible only when the provider clock has moved past the boundary.
        frontier = max(frontier, market.opening_at(exchange_ms - 1000))
    else:
        exchange_ms = None
    while selected:
        wanted = min(position.next_open for position in selected.values())
        if wanted >= frontier:
            return selected
        buffer.drain()
        buffer.discard_before(wanted)
        batch = []
        cursor = wanted
        while cursor in buffer.final and cursor < frontier and len(batch) < 40:
            batch.append((buffer.final[cursor], False))
            cursor += interval
        if not batch:
            if exchange_ms is None:
                exchange_ms = await adapter.server_time_ms()
            end_ms = min(frontier, wanted + adapter.history_limit * interval)
            history = await adapter.fetch_closed(market, wanted, end_ms, exchange_ms - 1000)
            historical = {bar.open_ms: bar for bar in history}
            buffer.drain()
            while cursor < end_ms and len(batch) < 40:
                if cursor in buffer.final:
                    batch.append((buffer.final[cursor], False))
                elif cursor in historical:
                    batch.append((historical[cursor], True))
                else:
                    break
                cursor += interval
            if not batch:
                raise UnresolvedGap("A confirmed candle could not be recovered")
            # Process this complete page in bounded transactions without repeating its HTTP request.
            while batch:
                selected = await apply_batch(fence, market, batch, selected)
                batch = []
                if selected:
                    while cursor < end_ms and len(batch) < 40:
                        if cursor in buffer.final:
                            batch.append((buffer.final[cursor], False))
                        elif cursor in historical:
                            batch.append((historical[cursor], True))
                        else:
                            break
                        cursor += interval
        else:
            selected = await apply_batch(fence, market, batch, selected)
    return selected
