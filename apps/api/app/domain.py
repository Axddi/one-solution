from datetime import UTC, datetime
from typing import Any
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.policy import Actor


class Conflict(Exception):
    pass


def now() -> datetime:
    return datetime.now(UTC)


async def setting(db: AsyncSession, key: str) -> Any:
    record = (await db.scalars(select(m.Setting).where(m.Setting.key == key))).one()
    return record.value


def audit(
    db: AsyncSession, actor: Actor, action: str, entity: m.Created,
    before: dict[str, Any] | None = None, after: dict[str, Any] | None = None,
) -> None:
    db.add(m.AuditLog(
        actor_user_id=actor.user_id, actor_role=actor.role, action=action,
        entity_type=getattr(type(entity), "__tablename__"), entity_id=entity.id, before=before, after=after,
        ip=actor.ip,
    ))
