import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
import random
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.orm import aliased

from ..config import settings
from ..db import sessions
from ..models import Destination, Event, Outbox, User, WorkerState, now
from ..security import decrypt
from ..services.discord import Delivery, format_event, send


logger = logging.getLogger("marketalert.delivery")


@dataclass(frozen=True)
class Claim:
    id: UUID
    token: UUID


def available(instant):
    return or_(
        and_(Outbox.status.in_(["PENDING", "RETRY"]), Outbox.next_attempt_at <= instant),
        and_(Outbox.status == "SENDING", Outbox.lease_until <= instant),
    )


async def claim(fence):
    async with sessions().begin() as db:
        worker = await fence.check(db)
        instant = now()
        if worker.discord_blocked_until and worker.discord_blocked_until > instant:
            return None
        other = aliased(Outbox)
        candidates = (select(Outbox.id, Destination.id.label("dest"), Outbox.user_id)
                      .join(User, and_(User.id == Outbox.user_id, User.status == "ACTIVE"))
                      .join(Destination, and_(Destination.id == Outbox.destination_id,
                                             Destination.user_id == Outbox.user_id,
                                             Destination.revision == Outbox.destination_revision,
                                             Destination.status == "ACTIVE"))
                      .where(available(instant), or_(Destination.next_send_at.is_(None),
                                                     Destination.next_send_at <= instant),
                             ~exists(select(other.id).where(other.user_id == Outbox.user_id,
                                                            other.status == "SENDING",
                                                            other.lease_until > instant)))
                      .order_by(Destination.next_send_at.asc().nulls_first(),
                                Outbox.next_attempt_at, Outbox.created_at, Outbox.id)
                      .limit(1).with_for_update(skip_locked=True, of=Destination))
        item = (await db.execute(candidates)).one_or_none()
        if item is None:
            return None
        row = await db.scalar(select(Outbox).where(Outbox.id == item.id, Outbox.user_id == item.user_id,
                                                   available(instant)).with_for_update(skip_locked=True))
        if row is None:
            return None
        if row.attempt_count >= settings().max_notification_attempts:
            row.status = "FAILED"
            row.last_error = "Delivery attempt limit reached."
            row.lease_until = row.lease_token = None
            return None
        row.status = "SENDING"
        row.attempt_count += 1
        row.lease_token = uuid4()
        row.lease_until = instant + timedelta(seconds=35)
        return Claim(row.id, row.lease_token)


async def delivery_data(fence, claim):
    async with sessions().begin() as db:
        worker = await fence.check(db)
        row = (await db.execute(
            select(Outbox, Event, Destination, User.timezone)
            .join(Event, and_(Event.id == Outbox.event_id, Event.user_id == Outbox.user_id))
            .join(User, and_(User.id == Outbox.user_id, User.status == "ACTIVE"))
            .join(Destination, and_(Destination.id == Outbox.destination_id, Destination.user_id == Outbox.user_id,
                                    Destination.revision == Outbox.destination_revision, Destination.status == "ACTIVE"))
            .where(Outbox.id == claim.id, Outbox.status == "SENDING", Outbox.lease_token == claim.token)
            .with_for_update(of=Destination)
        )).one_or_none()
        if not row:
            return None
        item, event, destination, zone = row
        if worker.discord_blocked_until and worker.discord_blocked_until > now():
            await db.execute(update(Outbox).where(Outbox.id == claim.id, Outbox.lease_token == claim.token)
                             .values(status="RETRY", attempt_count=Outbox.attempt_count - 1,
                                     next_attempt_at=worker.discord_blocked_until, lease_token=None, lease_until=None))
            return None
        changed = await db.scalar(update(Outbox).where(
            Outbox.id == claim.id, Outbox.lease_token == claim.token, Outbox.status == "SENDING"
        ).values(delivery_started_at=now()).returning(Outbox.id))
        if not changed:
            return None
        try:
            return decrypt(destination), format_event(event, zone)
        except (InvalidTag, KeyError, TypeError, ValueError):
            return None, None


async def complete(fence, claim, outcome):
    async with sessions().begin() as db:
        worker = await fence.check(db, exclusive=outcome.global_limit)
        if outcome.global_limit:
            blocked = now() + timedelta(seconds=outcome.retry_seconds or 2)
            if worker.discord_blocked_until is None or worker.discord_blocked_until < blocked:
                worker.discord_blocked_until = blocked
        destination = await db.scalar(select(Destination).join(Outbox, and_(
            Destination.id == Outbox.destination_id, Destination.user_id == Outbox.user_id,
            Destination.revision == Outbox.destination_revision)).where(
                Outbox.id == claim.id, Outbox.lease_token == claim.token).with_for_update(of=Destination))
        if destination is None:
            return
        row = await db.scalar(select(Outbox).where(Outbox.id == claim.id, Outbox.lease_token == claim.token,
                                                   Outbox.status == "SENDING").with_for_update())
        if row is None:
            return
        instant = now()
        row.last_error = outcome.error
        row.status = outcome.status
        row.lease_until = row.lease_token = None
        if outcome.status == "SENT":
            row.delivered_at = instant
            row.discord_message_id = outcome.message_id
        elif outcome.status == "RETRY":
            if row.attempt_count >= settings().max_notification_attempts:
                row.status = "FAILED"
            else:
                wait = outcome.retry_seconds if outcome.retry_seconds is not None else (
                    min(600, 2 ** row.attempt_count) + random.random())
                row.next_attempt_at = instant + timedelta(seconds=wait)
        permitted = instant + timedelta(seconds=max(outcome.retry_seconds or 0, outcome.bucket_seconds or 0, 0.5))
        if destination.next_send_at is None or destination.next_send_at < permitted:
            destination.next_send_at = permitted
        logger.info("discord_result event_id=%s status=%s attempt=%s", row.event_id, row.status, row.attempt_count)


async def dispatch(fence, client, item):
    data = await delivery_data(fence, item)
    if data is None:
        return
    url, content = data
    outcome = (await send(client, url, content) if url else
               Delivery("FAILED", "The saved Discord webhook could not be opened. Replace it and retry."))
    await complete(fence, item, outcome)


async def cancel_obsolete(fence):
    async with sessions().begin() as db:
        await fence.check(db)
        destination_exists = exists(select(Destination.id).where(
            Destination.id == Outbox.destination_id, Destination.user_id == Outbox.user_id,
            Destination.revision == Outbox.destination_revision, Destination.status == "ACTIVE"))
        owner_active = exists(select(User.id).where(User.id == Outbox.user_id, User.status == "ACTIVE"))
        await db.execute(update(Outbox).where(
            Outbox.status.in_(["PENDING", "RETRY", "SENDING"]),
            or_(~destination_exists, ~owner_active),
        ).values(status="CANCELLED", lease_until=None, lease_token=None, last_error="Discord destination is no longer available."))


async def deliver(fence, client):
    tasks = set()
    clock = asyncio.get_running_loop().time
    clean_after = 0
    try:
        while True:
            completed = {task for task in tasks if task.done()}
            tasks -= completed
            for task in completed:
                task.result()
            if clock() >= clean_after:
                await cancel_obsolete(fence)
                clean_after = clock() + 5
            if len(tasks) >= settings().delivery_concurrency:
                await asyncio.wait(tasks, timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                continue
            item = await claim(fence)
            if item:
                tasks.add(asyncio.create_task(dispatch(fence, client, item)))
            await asyncio.sleep(0.05 if item else 0.25)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
