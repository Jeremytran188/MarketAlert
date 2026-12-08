from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import ValidationError
from sqlalchemy import func, or_, select

from ..config import settings
from ..db import advisory_transaction_lock, notify
from ..models import Alert, Destination, Event, Outbox, StreamState, WorkerState, now
from ..providers.base import from_ms
from ..schemas import AlertInput, Input
from ..security import Auth, Db, limit, problem
from .markets import present_stream, worker_fresh


router = APIRouter()
MARKET_FIELDS = ("chart_symbol", "provider", "market_type", "instrument_id", "price_basis", "candle_alignment", "timeframe")
REPLACE_FIELDS = (*MARKET_FIELDS, "target_price", "condition", "frequency", "label")


class Changes(Input):
    chart_symbol: str | None = None
    provider: str | None = None
    market_type: str | None = None
    instrument_id: str | None = None
    price_basis: str | None = None
    candle_alignment: str | None = None
    timeframe: str | None = None
    target_price: str | None = None
    condition: str | None = None
    frequency: str | None = None
    label: str | None = None


async def owned_alert(db, user, alert_id, *, lock=False):
    query = select(Alert).where(Alert.id == alert_id, Alert.user_id == user.id, Alert.status != "DELETED")
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    alert = await db.scalar(query)
    if alert is None:
        raise problem(404, "alert_not_found", "Alert not found.")
    return alert


def serialize_alert(alert, stream, worker):
    feed = present_stream(stream)
    if not worker_fresh(worker):
        feed["status"] = "OFFLINE"
        feed["detail"] = "The monitoring worker is unavailable."
    readiness = feed["status"]
    if alert.status == "ACTIVE" and readiness == "LIVE" and (
        alert.cursor_open_ms is None or stream is None or
        (stream.last_open_time_ms is not None and alert.cursor_open_ms < stream.last_open_time_ms)
    ):
        readiness = "INITIALIZING"
    return {**{key: getattr(alert, key) for key in REPLACE_FIELDS},
            "id": alert.id, "target_price": f"{alert.target_price:f}", "status": alert.status,
            "revision": alert.revision, "activated_at": alert.activated_at, "updated_at": alert.updated_at,
            "last_triggered_at": alert.last_triggered_at, "readiness": readiness, "feed": feed}


async def enforce_quota(db, owner, stream_key, exclude=None):
    await advisory_transaction_lock(db, "marketalert:stream-admission")
    active = select(Alert).where(Alert.status == "ACTIVE")
    if exclude is not None:
        active = active.where(Alert.id != exclude)
    active = active.subquery()
    count = await db.scalar(select(func.count()).select_from(active).where(active.c.user_id == owner.id))
    if count >= settings().max_active_alerts_per_user:
        raise problem(409, "alert_quota", "The active alert quota has been reached.")
    present = await db.scalar(select(active.c.stream_key).where(active.c.stream_key == stream_key).limit(1))
    if present is None:
        streams = await db.scalar(select(func.count(func.distinct(active.c.stream_key))))
        if streams >= settings().max_streams:
            raise problem(409, "stream_quota", "The server is at its market stream limit.")


async def verify_market(request, body):
    market, chart, _ = await request.app.state.registry.resolve(**{key: getattr(body, key) for key in MARKET_FIELDS})
    return market, chart


def apply_alert(alert, body, market, chart):
    for key, value in market.to_dict().items():
        setattr(alert, key, value)
    alert.chart_symbol = chart
    alert.stream_key = market.key
    alert.target_price = body.target_price
    alert.condition = body.condition.value
    alert.frequency = body.frequency.value
    alert.label = body.label.strip() or None if body.label else None


def activate(alert):
    alert.status = "ACTIVE"
    alert.revision += 1
    alert.activated_at = alert.updated_at = now()
    alert.cursor_open_ms = None
    alert.previous_close = None


@router.get("/alerts")
async def alerts(context: Auth, db: Db, status: str | None = Query(None, max_length=12),
                 symbol: str | None = Query(None, max_length=80), provider: str | None = Query(None, max_length=16),
                 timeframe: str | None = Query(None, max_length=8),
                 market_type: str | None = Query(None, max_length=24), offset: int = Query(0, ge=0),
                 page_size: int = Query(100, ge=1, le=250)):
    query = (select(Alert, StreamState).outerjoin(StreamState, StreamState.stream_key == Alert.stream_key)
             .where(Alert.user_id == context[0].id, Alert.status != "DELETED"))
    for value, column in ((status, Alert.status), (provider, Alert.provider),
                          (timeframe, Alert.timeframe), (market_type, Alert.market_type)):
        if value:
            query = query.where(column == value)
    if symbol:
        query = query.where(or_(Alert.instrument_id.contains(symbol.upper(), autoescape=True),
                                Alert.chart_symbol.contains(symbol.upper(), autoescape=True)))
    worker = await db.get(WorkerState, 1)
    rows = (await db.execute(query.order_by(Alert.created_at.desc(), Alert.id).offset(offset).limit(page_size))).all()
    return [serialize_alert(alert, stream, worker) for alert, stream in rows]


@router.get("/alerts/{alert_id}")
async def get_alert(alert_id: UUID, context: Auth, db: Db):
    alert = await owned_alert(db, context[0], alert_id)
    return serialize_alert(alert, await db.get(StreamState, alert.stream_key), await db.get(WorkerState, 1))


@router.post("/alerts", status_code=201)
async def create_alert(body: AlertInput, request: Request, context: Auth, db: Db):
    owner = context[0]
    await limit("alert_create", owner.id, 25)
    market, chart = await verify_market(request, body)
    await enforce_quota(db, owner, market.key)
    count = await db.scalar(select(func.count()).select_from(Alert).where(Alert.user_id == owner.id,
                                                                         Alert.status != "DELETED"))
    if count >= settings().max_active_alerts_per_user * 5:
        raise problem(409, "saved_alert_quota", "Delete an unused alert before saving another.")
    destination_id = await db.scalar(select(Destination.id).where(
        Destination.user_id == owner.id, Destination.status == "ACTIVE"))
    alert = Alert(user_id=owner.id, destination_id=destination_id)
    apply_alert(alert, body, market, chart)
    db.add(alert)
    await db.flush()
    await notify(db)
    return serialize_alert(alert, await db.get(StreamState, alert.stream_key), await db.get(WorkerState, 1))


@router.patch("/alerts/{alert_id}")
async def edit_alert(alert_id: UUID, body: Changes, request: Request, context: Auth, db: Db):
    owner = context[0]
    await limit("alert_edit", owner.id, 30)
    alert = await owned_alert(db, owner, alert_id)
    values = {key: getattr(alert, key) for key in REPLACE_FIELDS}
    values["target_price"] = f"{alert.target_price:f}"
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise problem(422, "empty_edit", "Supply at least one alert field to edit.")
    try:
        replacement = AlertInput.model_validate({**values, **changes})
    except ValidationError:
        raise problem(422, "validation", "Check the market, price, condition and frequency.") from None
    market, chart = await verify_market(request, replacement)
    await enforce_quota(db, owner, market.key, alert_id)
    alert = await owned_alert(db, owner, alert_id, lock=True)
    apply_alert(alert, replacement, market, chart)
    activate(alert)
    await notify(db)
    return serialize_alert(alert, await db.get(StreamState, alert.stream_key), await db.get(WorkerState, 1))


@router.post("/alerts/{alert_id}/pause")
async def pause_alert(alert_id: UUID, context: Auth, db: Db):
    alert = await owned_alert(db, context[0], alert_id, lock=True)
    if alert.status != "ACTIVE":
        raise problem(409, "alert_state", "Only active alerts can be paused.")
    alert.status = "PAUSED"
    alert.updated_at = now()
    await notify(db)
    return {"status": alert.status}


async def reactivate(alert_id, owner, db, expected):
    alert = await owned_alert(db, owner, alert_id)
    await enforce_quota(db, owner, alert.stream_key, alert_id)
    alert = await owned_alert(db, owner, alert_id, lock=True)
    if alert.status != expected:
        raise problem(409, "alert_state", "This alert cannot be activated from its current state.")
    activate(alert)
    await notify(db)
    return {"status": alert.status, "revision": alert.revision}


@router.post("/alerts/{alert_id}/resume")
async def resume_alert(alert_id: UUID, context: Auth, db: Db):
    return await reactivate(alert_id, context[0], db, "PAUSED")


@router.post("/alerts/{alert_id}/rearm")
async def rearm_alert(alert_id: UUID, context: Auth, db: Db):
    return await reactivate(alert_id, context[0], db, "TRIGGERED")


@router.delete("/alerts/{alert_id}")
async def remove_alert(alert_id: UUID, context: Auth, db: Db):
    alert = await owned_alert(db, context[0], alert_id, lock=True)
    alert.status = "DELETED"
    alert.updated_at = now()
    await notify(db)
    return {"ok": True}


@router.get("/events")
async def events(context: Auth, db: Db, offset: int = Query(0, ge=0),
                 page_size: int = Query(25, ge=1, le=100)):
    query = (select(Event, Outbox)
             .join(Outbox, (Outbox.event_id == Event.id) & (Outbox.user_id == Event.user_id))
             .where(Event.user_id == context[0].id)
             .order_by(Event.detected_at.desc(), Event.id).offset(offset).limit(page_size + 1))
    rows = (await db.execute(query)).all()
    return {"items": [
        {**event.snapshot, "id": event.id, "alert_id": event.alert_id, "alert_revision": event.alert_revision,
         "actual_close": f"{event.actual_close:f}", "previous_close": f"{event.previous_close:f}"
         if event.previous_close is not None else None, "candle_closed_at": from_ms(event.candle_close_time_ms),
         "detected_at": event.detected_at, "recovered": event.recovered, "delivery": delivery.status,
         "attempts": delivery.attempt_count, "error": delivery.last_error, "delivered_at": delivery.delivered_at}
        for event, delivery in rows[:page_size]], "has_more": len(rows) > page_size}


@router.get("/summary")
async def summary(context: Auth, db: Db):
    owner = context[0].id
    statuses = dict((await db.execute(select(Alert.status, func.count()).where(
        Alert.user_id == owner, Alert.status != "DELETED").group_by(Alert.status))).all())
    failed = await db.scalar(select(func.count()).select_from(Outbox).where(
        Outbox.user_id == owner, Outbox.status == "FAILED"))
    return {"active": statuses.get("ACTIVE", 0), "paused": statuses.get("PAUSED", 0),
            "triggered": statuses.get("TRIGGERED", 0), "failed": failed}
