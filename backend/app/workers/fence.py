from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from ..db import sessions
from ..models import WorkerState, now


class FenceLost(RuntimeError):
    pass


class Fence:
    def __init__(self):
        self.generation = uuid4()

    async def start(self):
        async with sessions().begin() as db:
            values = {"id": 1, "generation": self.generation, "heartbeat_at": now()}
            await db.execute(insert(WorkerState).values(**values).on_conflict_do_update(
                index_elements=["id"], set_={key: value for key, value in values.items() if key != "id"}))

    async def check(self, db, *, exclusive=False):
        row = await db.scalar(select(WorkerState).where(WorkerState.id == 1).with_for_update(read=not exclusive))
        if row is None or row.generation != self.generation:
            raise FenceLost("Worker generation changed")
        return row
