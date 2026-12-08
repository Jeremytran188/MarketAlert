from datetime import timedelta
from uuid import UUID

from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Request
from sqlalchemy import select, update

from ..db import notify, sessions
from ..models import Destination, Outbox, WorkerState, now
from ..schemas import WebhookBody
from ..security import Auth, Db, audit, canonical_webhook, decrypt, encrypt, limit, problem
from ..services.discord import send


router = APIRouter()


async def destination_for(db, user_id, lock=False):
    stmt = select(Destination).where(Destination.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


def describe(destination):
    if destination is None or destination.status != "ACTIVE":
        return {"configured": False, "masked": None, "last_test_at": None, "last_test_result": None}
    return {"configured": True, "masked": "https://discord.com/api/webhooks/••••••",
            "last_test_at": destination.last_test_at, "last_test_result": destination.last_test_result}


async def cancel_pending(db, user_id):
    await db.execute(update(Outbox).where(
        Outbox.user_id == user_id, Outbox.status.in_(["PENDING", "RETRY", "SENDING"])).values(
            status="CANCELLED", lease_until=None, lease_token=None, last_error="Discord destination changed."))


@router.get("/settings/discord")
async def get_destination(context: Auth, db: Db):
    return describe(await destination_for(db, context[0].id))


@router.put("/settings/discord")
async def set_destination(body: WebhookBody, context: Auth, db: Db):
    user = context[0]
    await limit("webhook_changes", user.id, 8, 300)
    url = canonical_webhook(body.webhook_url.get_secret_value().strip())
    destination = await destination_for(db, user.id, lock=True)
    if destination:
        destination.revision += 1
        await cancel_pending(db, user.id)
    else:
        destination = Destination(user_id=user.id)
        db.add(destination)
        await db.flush()
    destination.status = "ACTIVE"
    destination.last_test_at = None
    destination.last_test_result = None
    encrypt(destination, url)
    audit(db, user.id, "destination_configured", "discord_destination", destination.id)
    await notify(db)
    return describe(destination)


@router.delete("/settings/discord")
async def remove_destination(context: Auth, db: Db):
    user = context[0]
    destination = await destination_for(db, user.id, lock=True)
    if destination and destination.status == "ACTIVE":
        destination.status = "REMOVED"
        destination.revision += 1
        destination.nonce = destination.encrypted_webhook = None
        destination.last_test_at = destination.last_test_result = None
        await cancel_pending(db, user.id)
        audit(db, user.id, "destination_removed", "discord_destination", destination.id)
        await notify(db)
    return describe(destination)


@router.post("/notifications/test")
async def test_destination(request: Request, context: Auth, db: Db):
    user = context[0]
    await limit("webhook_test", user.id, 4, 60)
    await limit("webhook_test_global", "global", 20, 60)
    destination = await destination_for(db, user.id, lock=True)
    if not destination or destination.status != "ACTIVE":
        raise problem(409, "missing_webhook", "Configure a Discord webhook first.")
    worker = await db.get(WorkerState, 1)
    blocked = worker.discord_blocked_until if worker else None
    instant = now()
    if (blocked and blocked > instant) or (destination.next_send_at and destination.next_send_at > instant):
        raise problem(429, "discord_limited", "Discord delivery is busy. Try again in a moment.")
    active_send = await db.scalar(select(Outbox.id).where(
        Outbox.user_id == user.id, Outbox.status == "SENDING", Outbox.lease_until > instant).limit(1))
    if active_send:
        raise problem(429, "discord_limited", "Discord delivery is busy. Try again in a moment.")
    try:
        url = decrypt(destination)
    except (InvalidTag, KeyError, TypeError, ValueError):
        raise problem(409, "invalid_destination", "Replace the saved Discord webhook.") from None
    destination.next_send_at = instant + timedelta(seconds=12)
    destination_id, revision = destination.id, destination.revision
    audit(db, user.id, "destination_tested", "discord_destination", destination.id)
    await db.commit()
    outcome = await send(request.app.state.client, url, "MarketAlert test notification. Your Discord webhook is connected.")
    async with sessions().begin() as result_db:
        if outcome.global_limit:
            worker = await result_db.get(WorkerState, 1, with_for_update=True)
            blocked_until = now() + timedelta(seconds=outcome.retry_seconds or 2)
            if worker and (worker.discord_blocked_until is None or worker.discord_blocked_until < blocked_until):
                worker.discord_blocked_until = blocked_until
        row = await result_db.scalar(select(Destination).where(
            Destination.id == destination_id, Destination.user_id == user.id,
            Destination.revision == revision).with_for_update())
        if row:
            row.last_test_at = now()
            row.last_test_result = "Test notification delivered." if outcome.status == "SENT" else outcome.error
            row.next_send_at = now() + timedelta(seconds=max(outcome.retry_seconds or 0, outcome.bucket_seconds or 0, 0.5))
    return {"status": outcome.status, "message": "Test notification delivered." if outcome.status == "SENT" else outcome.error}


@router.post("/events/{event_id}/retry", status_code=202)
async def retry(event_id: UUID, context: Auth, db: Db):
    owner = context[0]
    await limit("retry", owner.id, 30)
    destination = await destination_for(db, owner.id, lock=True)
    row = await db.scalar(select(Outbox).where(
        Outbox.event_id == event_id, Outbox.user_id == owner.id).with_for_update())
    if row is None:
        raise problem(404, "event_not_found", "Event not found.")
    if row.status not in {"FAILED", "CANCELLED"}:
        raise problem(409, "delivery_state", "This delivery is not eligible for a manual retry.")
    if destination is None or destination.status != "ACTIVE":
        raise problem(409, "missing_webhook", "Configure a Discord webhook before retrying.")
    row.destination_id = destination.id
    row.destination_revision = destination.revision
    row.status = "PENDING"
    row.attempt_count = 0
    row.next_attempt_at = now()
    row.last_error = None
    row.lease_token = row.lease_until = None
    await notify(db)
    return {"status": row.status}
