from dataclasses import dataclass
import logging
from time import perf_counter
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..db import sessions
from ..models import Alert, Destination, Event, Outbox, StreamState, User, now
from ..providers.base import from_ms
from .rules import qualifies


logger = logging.getLogger("marketalert.candles")


@dataclass(frozen=True)
class Position:
    revision: int
    next_open: int


def next_open(alert, market):
    if alert.cursor_open_ms is not None:
        return alert.cursor_open_ms + market.interval_ms
    return market.opening_at(int(alert.activated_at.timestamp()) * 1000
                             + alert.activated_at.microsecond // 1000) - market.interval_ms


def matching_alerts(market):
    return (select(Alert).join(User, User.id == Alert.user_id)
            .where(Alert.stream_key == market.key, Alert.status == "ACTIVE", User.status == "ACTIVE"))


async def positions(market):
    async with sessions()() as db:
        rows = (await db.scalars(matching_alerts(market))).all()
        return {row.id: Position(row.revision, next_open(row, market)) for row in rows}


async def set_status(fence, market, status, detail=None, *, reconnect=False):
    async with sessions().begin() as db:
        await fence.check(db)
        stamp = now()
        stmt = insert(StreamState).values(stream_key=market.key, status=status, detail=detail, updated_at=stamp,
                                          reconnects=int(reconnect))
        await db.execute(stmt.on_conflict_do_update(index_elements=["stream_key"], set_={
            "status": status, "detail": detail, "updated_at": stamp,
            "reconnects": StreamState.reconnects + int(reconnect),
        }))


async def apply_batch(fence, market, batch, selected):
    if any(bar.market != market for bar, _ in batch):
        raise ValueError("Unexpected candle stream")
    started = perf_counter()
    async with sessions().begin() as db:
        await fence.check(db)
        if selected:
            # Match the account deletion lock order before locking any alert rows.
            await db.execute(select(User.id).where(User.id.in_(select(Alert.user_id).where(
                Alert.id.in_(list(selected)), Alert.stream_key == market.key)), User.status == "ACTIVE")
                .order_by(User.id).with_for_update(read=True, key_share=True))
        alerts = (await db.scalars(
            matching_alerts(market).where(Alert.id.in_(list(selected))).order_by(Alert.id).with_for_update(of=Alert)
        )).all() if selected else []
        alerts = [alert for alert in alerts if alert.revision == selected[alert.id].revision]
        owners = {alert.user_id for alert in alerts}
        destinations = dict((await db.execute(
            select(Destination.user_id, Destination).where(Destination.user_id.in_(owners),
                                                            Destination.status == "ACTIVE")
        )).all()) if owners else {}
        latest = batch[-1][0]
        stamp = now()
        stmt = insert(StreamState).values(stream_key=market.key, status="INITIALIZING", updated_at=stamp,
                                          last_open_time_ms=latest.open_ms, last_close_time_ms=latest.close_ms,
                                          last_close=latest.close)
        await db.execute(stmt.on_conflict_do_update(
            index_elements=["stream_key"],
            set_={key: getattr(stmt.excluded, key) for key in
                  ("last_open_time_ms", "last_close_time_ms", "last_close", "updated_at")},
            where=(StreamState.last_open_time_ms.is_(None) | (StreamState.last_open_time_ms < latest.open_ms)),
        ))
        new_events = []
        for alert in alerts:
            for bar, recovered in batch:
                if bar.open_ms != next_open(alert, market) or alert.status != "ACTIVE":
                    continue
                previous = alert.previous_close
                alert.cursor_open_ms, alert.previous_close = bar.open_ms, bar.close
                if from_ms(bar.close_ms) <= alert.activated_at:
                    continue
                if not qualifies(alert.condition, alert.target_price, bar.close, previous):
                    continue
                event_id = uuid4()
                snapshot = {**market.to_dict(), "chart_symbol": alert.chart_symbol, "label": alert.label,
                            "target_price": f"{alert.target_price:f}", "condition": alert.condition,
                            "frequency": alert.frequency, "finality": bar.finality,
                            "provider_event_ms": bar.provider_event_ms}
                event = Event(id=event_id, user_id=alert.user_id, alert_id=alert.id, alert_revision=alert.revision,
                              snapshot=snapshot, previous_close=previous, actual_close=bar.close,
                              candle_open_time_ms=bar.open_ms, candle_close_time_ms=bar.close_ms,
                              exchange_received_at=bar.received_at, detected_at=stamp, recovered=recovered)
                destination = destinations.get(alert.user_id)
                row = Outbox(event_id=event_id, user_id=alert.user_id,
                             destination_id=destination.id if destination else None,
                             destination_revision=destination.revision if destination else None,
                             status="PENDING" if destination else "FAILED",
                             last_error=None if destination else "No Discord webhook is configured.")
                db.add(event)
                new_events.append(row)
                alert.last_triggered_at = stamp
                if alert.frequency == "ONCE":
                    alert.status = "TRIGGERED"
                    alert.updated_at = stamp
        # No ORM relationships are required for reads. Flush parents before inserting composite references.
        await db.flush()
        db.add_all(new_events)
        remaining = {alert.id: Position(alert.revision, next_open(alert, market))
                     for alert in alerts if alert.status == "ACTIVE"}
    if new_events:
        committed_at = now()
        logger.info("events_committed stream=%s candles=%s events=%s close_boundary_ms=%s committed_at=%s transaction_ms=%.2f",
                    market.key, len(batch), len(new_events), batch[-1][0].close_ms,
                    committed_at.isoformat(), (perf_counter() - started) * 1000)
    return remaining
