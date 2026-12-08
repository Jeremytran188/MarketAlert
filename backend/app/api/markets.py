from fastapi import APIRouter, Query, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

from ..config import settings
from ..db import sessions
from ..models import Alert, Outbox, StreamState, User, WorkerState, now
from ..providers.base import Market, from_ms
from ..schemas import MarketInput
from ..security import Admin, Auth, Db, limit


router = APIRouter()


def worker_fresh(worker):
    return bool(worker and (now() - worker.heartbeat_at).total_seconds() < 20)


def present_stream(stream):
    if stream is None:
        return {"status": "INITIALIZING"}
    return {"status": stream.status, "detail": stream.detail, "last_close": f"{stream.last_close:f}"
            if stream.last_close is not None else None, "last_closed_at": from_ms(stream.last_close_time_ms)
            if stream.last_close_time_ms is not None else None, "updated_at": stream.updated_at,
            "reconnects": stream.reconnects}


async def active_streams(db):
    return (await db.scalars(select(StreamState).where(
        StreamState.stream_key.in_(select(Alert.stream_key).where(Alert.status == "ACTIVE",
                                                                  Alert.user_id.in_(select(User.id).where(User.status == "ACTIVE"))))
    ).order_by(StreamState.stream_key))).all()


@router.get("/providers")
async def providers(request: Request, context: Auth, db: Db):
    worker = await db.get(WorkerState, 1)
    streams = await active_streams(db)
    result = []
    for item in request.app.state.registry.capabilities():
        prefix = f"{item['provider']}/{item['market_type']}/"
        matches = [stream for stream in streams if stream.stream_key.startswith(prefix)]
        statuses = {stream.status for stream in matches}
        status = "IDLE"
        if not item["enabled"]:
            status = "DISABLED"
        elif not worker_fresh(worker):
            status = "OFFLINE"
        elif statuses & {"DEGRADED", "OFFLINE"}:
            status = "DEGRADED"
        elif "INITIALIZING" in statuses:
            status = "INITIALIZING"
        elif "LIVE" in statuses:
            status = "LIVE"
        freshest = max((stream.last_close_time_ms for stream in matches if stream.last_close_time_ms is not None),
                       default=None)
        result.append({**item, "status": status, "last_closed_at": from_ms(freshest) if freshest is not None else None})
    return result


@router.get("/markets")
async def markets(request: Request, context: Auth, provider: str = Query(max_length=16),
                  market_type: str = Query(max_length=24), q: str = Query("", max_length=48),
                  offset: int = Query(0, ge=0), page_size: int = Query(20, ge=1, le=100)):
    await limit("market_lookup", context[0].id, 120)
    items = await request.app.state.registry.instruments((provider, market_type))
    matches = [item for item in sorted(items.values(), key=lambda item: item.symbol)
               if item.active and q.upper().strip() in item.symbol]
    return {"items": [{"instrument_id": item.symbol, "base": item.base, "quote": item.quote}
                      for item in matches[offset:offset + page_size]], "total": len(matches)}


@router.post("/markets/resolve")
async def resolve_market(body: MarketInput, request: Request, context: Auth):
    await limit("market_resolve", context[0].id, 60)
    market, chart, item = await request.app.state.registry.resolve(**body.model_dump())
    display = {"spot": "Spot", "usdm_perpetual": "USDⓈ-M Perpetual", "usdt_perpetual": "USDT Perpetual"}
    return {**market.to_dict(), "chart_symbol": chart, "base": item.base, "quote": item.quote,
            "status": "AVAILABLE", "display_name": f"{market.provider.title()} {display[market.market_type]} · {item.symbol}"}


@router.get("/health")
async def health(response: Response):
    try:
        async with sessions()() as db:
            worker = await db.get(WorkerState, 1)
            good = worker_fresh(worker)
            stream_problem = any(s.status in {"OFFLINE", "DEGRADED"} for s in await active_streams(db))
            oldest = await db.scalar(select(func.min(Outbox.created_at)).where(Outbox.status.in_(["PENDING", "SENDING", "RETRY"])))
            outbox_delayed = bool(oldest and (now() - oldest).total_seconds() > 300)
    except SQLAlchemyError:
        response.status_code = 503
        return {"status": "unavailable", "database": "offline"}
    if not good or stream_problem or outbox_delayed:
        response.status_code = 503
    return {"status": "ok" if response.status_code != 503 else "degraded", "database": "ok",
            "worker": "ok" if good else "offline", "feeds": "degraded" if stream_problem else "ok",
            "delivery": "delayed" if outbox_delayed else "ok"}


@router.get("/health/api")
async def api_health(response: Response):
    try:
        async with sessions()() as db:
            await db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ok"}


@router.get("/admin/health")
async def admin_health(admin: Admin, db: Db):
    worker = await db.get(WorkerState, 1)
    streams = await active_streams(db)
    deliveries = dict((await db.execute(select(Outbox.status, func.count()).group_by(Outbox.status))).all())
    available = await db.scalar(select(func.count(func.distinct(Alert.stream_key))).where(Alert.status == "ACTIVE"))
    oldest = await db.scalar(select(func.min(Outbox.created_at)).where(Outbox.status.in_(["PENDING", "SENDING", "RETRY"])))
    return {"worker_online": worker_fresh(worker), "worker_heartbeat": worker.heartbeat_at if worker else None,
            "streams": [{**Market.from_key(row.stream_key).to_dict(), **present_stream(row)} for row in streams],
            "active_streams": available, "max_streams": settings().max_streams,
            "active_accounts": await db.scalar(select(func.count()).select_from(User).where(User.status == "ACTIVE")),
            "outbox": deliveries, "oldest_pending_at": oldest}
