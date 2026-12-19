from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app import models as m
from app.administration import (
    change_price,
    change_role,
    record_refund,
    request_payout,
    transition_payout,
    transition_technician,
)
from app.api_jobs import Paise, PositivePaise
from app.auth import ActiveActor, Db, require_permission
from app.domain import audit
from app.ledger import technician_balance
from app.policy import (
    Actor,
    hidden,
    require,
    require_customer_row,
    require_technician_row,
)

router = APIRouter()


class RoleChange(BaseModel):
    role: Literal["customer", "technician", "admin_super", "admin_dispatcher", "admin_support"]
    revoke: bool = False


class ProfileTransition(BaseModel):
    status: Literal["pending_approval", "active", "rejected", "suspended"]
    reason: str | None = Field(default=None, max_length=500)


class PriceChange(BaseModel):
    price_paise: Paise
    visit_fee_paise: Paise


class Refund(BaseModel):
    amount_paise: PositivePaise
    reference: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")
    refund_booking_fee: bool = False


class PayoutRequest(BaseModel):
    technician_id: UUID
    amount_paise: PositivePaise
    method: Literal["bank", "upi", "cash"]
    period_start: date
    period_end: date


class PayoutTransition(BaseModel):
    status: Literal["approved", "paid", "failed"]
    reference: str | None = Field(default=None, min_length=1, max_length=100)


class ComplaintDecision(BaseModel):
    status: Literal["open", "in_progress", "resolved", "rejected"]
    resolution_note: str | None = Field(default=None, max_length=3000)


@router.patch("/users/{user_id}/roles")
async def roles(user_id: UUID, body: RoleChange, db: Db, actor: ActiveActor) -> dict[str, str]:
    role = await change_role(db, actor, user_id, body.role, revoke=body.revoke)
    return {"role": body.role, "status": role.status}


@router.patch("/technicians/{profile_id}/status")
async def technician_status(
    profile_id: UUID, body: ProfileTransition, db: Db, actor: ActiveActor,
) -> dict[str, str]:
    profile = await transition_technician(db, actor, profile_id, body.status, body.reason)
    return {"status": profile.status}


@router.get("/technicians/{profile_id}")
async def profile(profile_id: UUID, db: Db, actor: ActiveActor) -> dict[str, Any]:
    await require_technician_row(db, actor, "technician:view", profile_id)
    row = await db.get(m.TechnicianProfile, profile_id)
    if row is None:
        raise hidden()
    return {field: getattr(row, field) for field in (
        "id", "display_name", "photo_url", "status", "is_online", "last_location_at",
        "rating_avg", "rating_count",
    )}


@router.get("/technicians/{profile_id}/documents")
async def documents(profile_id: UUID, db: Db, actor: ActiveActor) -> list[dict[str, Any]]:
    await require_technician_row(db, actor, "technician:documents", profile_id)
    if await db.get(m.TechnicianProfile, profile_id) is None:
        raise hidden()
    rows = (await db.scalars(select(m.TechnicianDocument).where(
        m.TechnicianDocument.technician_id == profile_id
    ))).all()
    return [
        {field: getattr(row, field) for field in ("id", "type", "status", "id_last_four", "reviewed_at")}
        for row in rows
    ]


@router.get("/technicians/{profile_id}/earnings")
async def earnings(profile_id: UUID, db: Db, actor: ActiveActor) -> dict[str, int]:
    await require_technician_row(db, actor, "ledger:view", profile_id)
    if await db.get(m.TechnicianProfile, profile_id) is None:
        raise hidden()
    return {"balance_paise": await technician_balance(db, profile_id)}


@router.get("/payments/{payment_id}")
async def payment_info(payment_id: UUID, db: Db, actor: ActiveActor) -> dict[str, Any]:
    require(actor, "payment:view")
    payment = await db.get(m.Payment, payment_id)
    if payment is None:
        raise hidden()
    job = (await db.scalars(select(m.Job).where(m.Job.id == payment.job_id))).one()
    require_customer_row(actor, "payment:view", job.customer_id)
    refunded = await db.scalar(select(func.sum(m.PaymentRefund.amount_paise)).where(
        m.PaymentRefund.payment_id == payment_id
    ))
    return {
        "id": payment.id, "job_id": job.id, "method": payment.method,
        "status": payment.status, "amount_paise": payment.amount_paise,
        "refunded_paise": int(refunded or 0),
    }


@router.post("/payments/{payment_id}/refunds", status_code=201)
async def refund(payment_id: UUID, body: Refund, db: Db, actor: ActiveActor) -> dict[str, str]:
    result = await record_refund(db, actor, payment_id, body.amount_paise, body.reference,
                                 refund_booking_fee=body.refund_booking_fee)
    return {"status": result.status}


@router.post("/services/{service_id}/prices", status_code=201)
async def edit_price(service_id: UUID, body: PriceChange, db: Db, actor: ActiveActor) -> dict[str, UUID]:
    price = await change_price(db, actor, service_id, body.price_paise, body.visit_fee_paise)
    return {"id": price.id}


@router.post("/payouts", status_code=201)
async def new_payout(body: PayoutRequest, db: Db, actor: ActiveActor) -> dict[str, UUID]:
    payout = await request_payout(
        db, actor, body.technician_id, body.amount_paise,
        body.method, body.period_start, body.period_end,
    )
    return {"id": payout.id}


@router.patch("/payouts/{payout_id}")
async def move_payout(payout_id: UUID, body: PayoutTransition, db: Db, actor: ActiveActor) -> dict[str, str]:
    payout = await transition_payout(db, actor, payout_id, body.status, body.reference)
    return {"status": payout.status}


@router.patch("/complaints/{complaint_id}")
async def resolve_complaint(
    complaint_id: UUID, body: ComplaintDecision, db: Db,
    actor: Annotated[Actor, Depends(require_permission("complaint:manage"))],
) -> dict[str, str]:
    complaint = await db.get(m.Complaint, complaint_id, with_for_update=True)
    if complaint is None:
        raise hidden()
    previous = complaint.status
    complaint.status, complaint.resolution_note = body.status, body.resolution_note
    complaint.resolved_by = actor.user_id if body.status in {"resolved", "rejected"} else None
    audit(db, actor, "complaint:update", complaint, {"status": previous}, {"status": body.status})
    return {"status": complaint.status}


@router.get("/ledger/entries")
async def ledger_entries(
    db: Db, actor: Annotated[Actor, Depends(require_permission("ledger:view_all"))],
) -> list[dict[str, Any]]:
    rows = (await db.scalars(select(m.LedgerEntry).order_by(
        m.LedgerEntry.created_at.desc(), m.LedgerEntry.id.desc()
    ).limit(100))).all()
    return [
        {field: getattr(row, field) for field in (
            "id", "transaction_id", "account_id", "job_id", "payment_id", "payout_id",
            "direction", "amount_paise", "entry_type", "reference", "created_at",
        )}
        for row in rows
    ]


@router.get("/audit-logs")
async def audit_logs(
    db: Db, actor: Annotated[Actor, Depends(require_permission("audit:view"))],
) -> list[dict[str, Any]]:
    rows = (await db.scalars(select(m.AuditLog).order_by(
        m.AuditLog.created_at.desc(), m.AuditLog.id.desc()
    ).limit(100))).all()
    return [
        {field: getattr(row, field) for field in (
            "id", "actor_user_id", "actor_role", "action", "entity_type", "entity_id",
            "before", "after", "ip", "created_at",
        )}
        for row in rows
    ]
