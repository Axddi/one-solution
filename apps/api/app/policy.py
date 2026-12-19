from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.permissions import CUSTOMER, PERMISSIONS, TECH

JOB_MONEY_FIELDS = (
    "cancellation_fee_paise", "visit_fee_paise", "quoted_amount_paise", "extra_charges_total_paise",
    "discount_paise", "final_amount_paise", "commission_bps_applied",
    "booking_fee_paise", "commission_rule_applied",
    "commission_amount_paise", "technician_earning_paise", "payment_method", "payment_status",
)


@dataclass(frozen=True)
class Actor:
    user_id: UUID
    role: str
    ip: str | None = None


def permits(actor: Actor, permission: str) -> bool:
    return actor.role in PERMISSIONS[permission]


def require(actor: Actor, permission: str) -> None:
    if not permits(actor, permission):
        raise HTTPException(403, "Permission denied")


def hidden() -> HTTPException:
    return HTTPException(404, "Resource not found")


async def technician_id(db: AsyncSession, actor: Actor) -> UUID | None:
    return await db.scalar(select(m.TechnicianProfile.id).where(
        m.TechnicianProfile.user_id == actor.user_id
    ))


async def require_technician_row(
    db: AsyncSession, actor: Actor, permission: str, target: UUID
) -> None:
    require(actor, permission)
    if actor.role == TECH and await technician_id(db, actor) != target:
        raise hidden()


async def require_job_view(db: AsyncSession, actor: Actor, job: m.Job) -> None:
    if permits(actor, "job:view_all"):
        return
    require(actor, "job:view_own")
    if actor.role == CUSTOMER and actor.user_id == job.customer_id:
        return
    if actor.role == TECH:
        own_id = await technician_id(db, actor)
        if own_id is not None and job.assigned_technician_id == own_id:
            return
        if own_id is not None and await db.scalar(select(m.JobDispatchOffer.id).where(
            m.JobDispatchOffer.job_id == job.id,
            m.JobDispatchOffer.technician_id == own_id,
            m.JobDispatchOffer.response.is_(None),
            m.JobDispatchOffer.expires_at > func.now(),
        ).limit(1)):
            return
    raise hidden()


def require_customer_row(actor: Actor, permission: str, owner_id: UUID) -> None:
    require(actor, permission)
    if actor.role == CUSTOMER and actor.user_id != owner_id:
        raise hidden()
