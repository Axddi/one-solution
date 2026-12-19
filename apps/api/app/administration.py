from datetime import date
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.domain import Conflict, audit, now, setting
from app.jobs import lock_job
from app.ledger import post_transfer
from app.permissions import ADMINS, CUSTOMER, TECH
from app.policy import Actor, hidden, permits, require, require_technician_row

TECHNICIAN_TRANSITIONS = {
    "onboarding": {"pending_approval"},
    "pending_approval": {"active", "rejected"},
    "active": {"suspended"},
    "suspended": {"active", "rejected"},
    "rejected": {"pending_approval"},
}
PAYOUT_TRANSITIONS = {
    "requested": {"approved", "failed"},
    "approved": {"paid", "failed"},
    "paid": set(),
    "failed": set(),
}


async def change_role(
    db: AsyncSession, actor: Actor, user_id: UUID, role_name: str, *, revoke: bool,
) -> m.UserRole:
    require(actor, "user:grant_role")
    if actor.user_id == user_id and role_name in ADMINS and not revoke:
        raise HTTPException(403, "Admin roles cannot be self-granted")
    user = await db.get(m.User, user_id, with_for_update=True)
    role = await db.scalar(select(m.Role).where(m.Role.name == role_name))
    if user is None or role is None or user.deleted_at is not None:
        raise hidden()
    membership = await db.scalar(select(m.UserRole).where(
        m.UserRole.user_id == user_id, m.UserRole.role_id == role.id
    ))
    old = membership.status if membership else None
    if revoke and membership is None:
        raise hidden()
    status = "revoked" if revoke else "pending" if role_name == TECH else "active"
    if old == status or (not revoke and old == "active"):
        raise Conflict("Role already has the requested state")
    if membership is None:
        membership = m.UserRole(user_id=user_id, role_id=role.id)
        db.add(membership)
    membership.status, membership.granted_by, membership.granted_at = status, actor.user_id, now()
    if role_name == TECH:
        profile = await db.scalar(select(m.TechnicianProfile).where(
            m.TechnicianProfile.user_id == user_id
        ).with_for_update())
        if profile is None and not revoke:
            db.add(m.TechnicianProfile(user_id=user_id, display_name=user.name))
        if profile is not None and revoke:
            profile.is_online = False
            if profile.status == "active":
                profile.status = "suspended"
    await db.flush()
    audit(db, actor, "user:revoke_role" if revoke else "user:grant_role", membership,
          {"status": old}, {"status": status, "role": role_name, "user_id": str(user_id)})
    return membership


async def transition_technician(
    db: AsyncSession, actor: Actor, profile_id: UUID, status: str, reason: str | None = None,
) -> m.TechnicianProfile:
    profile = await db.get(m.TechnicianProfile, profile_id)
    if profile is None:
        raise hidden()
    if status == "pending_approval" and actor.role == CUSTOMER:
        require(actor, "technician:apply")
        if profile.user_id != actor.user_id:
            raise hidden()
    else:
        require(actor, "technician:approve")
        if status == "active" and profile.user_id == actor.user_id:
            raise HTTPException(403, "Technicians cannot approve themselves")
    await db.get(m.User, profile.user_id, with_for_update=True)
    profile = await db.get(m.TechnicianProfile, profile_id, with_for_update=True,
                           populate_existing=True)
    if profile is None:
        raise hidden()
    previous = profile.status
    if status not in TECHNICIAN_TRANSITIONS[previous]:
        raise Conflict("Invalid technician transition")
    membership = await db.scalar(select(m.UserRole).join(
        m.Role, m.Role.id == m.UserRole.role_id
    ).where(m.UserRole.user_id == profile.user_id, m.Role.name == TECH).with_for_update(of=m.UserRole))
    if membership is None or membership.status == "revoked":
        raise Conflict("Technician role must be granted first")
    old_membership = membership.status
    profile.status = status
    if status == "active":
        membership.status = "active"
        profile.approved_by, profile.approved_at = actor.user_id, now()
        profile.rejection_reason = None
    else:
        membership.status = "pending"
        profile.is_online = False
        profile.rejection_reason = reason if status == "rejected" else None
    if status == "suspended":
        from app.background import system_transition
        offers = select(m.JobDispatchOffer.job_id).where(m.JobDispatchOffer.technician_id==profile.id,m.JobDispatchOffer.response.is_(None))
        for job in await db.scalars(select(m.Job).where(m.Job.id.in_(offers)).order_by(m.Job.id).with_for_update()):
            offer = await db.scalar(select(m.JobDispatchOffer).where(m.JobDispatchOffer.job_id==job.id,m.JobDispatchOffer.technician_id==profile.id,m.JobDispatchOffer.response.is_(None)))
            if offer and job.status=="offered":
                offer.response,offer.responded_at="withdrawn",now()
                system_transition(db,job,"awaiting_assignment",offer.responded_at)
    if membership.status != old_membership:
        audit(db, actor, "user:technician_role_status", membership,
              {"status": old_membership}, {"status": membership.status})
    audit(db, actor, "technician:approve" if status == "active" else "technician:transition",
          profile, {"status": previous}, {"status": status, "reason": reason})
    return profile


async def change_price(
    db: AsyncSession, actor: Actor, service_id: UUID, price_paise: int, visit_fee_paise: int,
) -> m.ServicePrice:
    require(actor, "price:edit")
    if await db.get(m.Service, service_id, with_for_update=True) is None:
        raise hidden()
    previous = await db.scalar(select(m.ServicePrice).where(
        m.ServicePrice.service_id == service_id, m.ServicePrice.effective_to.is_(None)
    ).order_by(m.ServicePrice.effective_from.desc()).limit(1))
    at = now()
    before = None
    if previous is not None:
        if previous.effective_from >= at:
            raise Conflict("Service already has a scheduled price")
        previous.effective_to = at
        before = {"price_paise": previous.price_paise, "visit_fee_paise": previous.visit_fee_paise}
        await db.flush()
    price = m.ServicePrice(
        service_id=service_id, price_paise=price_paise, visit_fee_paise=visit_fee_paise,
        effective_from=at,
    )
    db.add(price)
    await db.flush()
    audit(db, actor, "price:edit", price, before,
          {"price_paise": price_paise, "visit_fee_paise": visit_fee_paise})
    return price


async def request_payout(
    db: AsyncSession, actor: Actor, technician_id: UUID, amount_paise: int,
    method: str, period_start: date, period_end: date,
) -> m.Payout:
    await require_technician_row(db, actor, "payout:request", technician_id)
    if period_start > period_end:
        raise Conflict("Invalid payout period")
    if await db.get(m.TechnicianProfile, technician_id) is None:
        raise hidden()
    payout = m.Payout(
        technician_id=technician_id, amount_paise=amount_paise, method=method,
        period_start=period_start, period_end=period_end,
    )
    db.add(payout)
    await db.flush()
    audit(db, actor, "payout:request", payout, after={"amount_paise": amount_paise})
    return payout


async def transition_payout(
    db: AsyncSession, actor: Actor, payout_id: UUID, status: str, reference: str | None,
) -> m.Payout:
    require(actor, "payout:approve")
    payout = await db.get(m.Payout, payout_id, with_for_update=True, populate_existing=True)
    if payout is None:
        raise hidden()
    old = payout.status
    if status not in PAYOUT_TRANSITIONS[old]:
        raise Conflict("Invalid payout transition")
    if status == "approved":
        payout.approved_by = actor.user_id
    if status == "paid":
        if not reference:
            raise HTTPException(422, "Payment reference required")
        if await db.scalar(select(m.Payout.id).where(m.Payout.reference == reference)):
            raise Conflict("Payment reference already used")
        await post_transfer(
            db, actor, technician_id=payout.technician_id, technician_direction="debit",
            amount_paise=payout.amount_paise, entry_type="payout", reference=f"payout:{payout.id}",
            payout_id=payout.id,
        )
        payout.paid_at, payout.reference = now(), reference
    payout.status = status
    audit(db, actor, f"payout:{status}", payout, {"status": old},
          {"status": status, "amount_paise": payout.amount_paise, "reference": payout.reference})
    return payout


async def record_refund(
    db: AsyncSession, actor: Actor, payment_id: UUID, amount_paise: int, reference: str,
    *, refund_booking_fee: bool = False,
) -> m.Payment:
    require(actor, "refund:issue_small")
    payment = await db.get(m.Payment, payment_id)
    if payment is None:
        raise hidden()
    job = await lock_job(db, payment.job_id)
    payment = await db.get(m.Payment, payment_id, with_for_update=True, populate_existing=True)
    if payment is None:
        raise hidden()
    # Lock the job first so cumulative limits hold across simultaneous refunds.
    refunds = (await db.scalars(select(m.PaymentRefund).where(
        m.PaymentRefund.payment_id == payment_id
    ))).all()
    for refund in refunds:
        if refund.reference == reference:
            if refund.amount_paise != amount_paise or bool(refund.booking_fee_paise) != refund_booking_fee:
                raise Conflict("Refund reference already used with different amount")
            return payment
    if (
        payment.status != "captured" or job.status != "completed"
        or job.assigned_technician_id is None or job.commission_bps_applied is None
    ):
        raise Conflict("Only a captured payment for a completed job can be refunded")
    old = sum(refund.amount_paise for refund in refunds)
    total = old + amount_paise
    if not permits(actor, "refund:issue_any"):
        limit = await setting(db, "support_refund_limit_paise")
        if total > limit:
            raise HTTPException(403, "Support refund limit exceeded")
    if total > payment.amount_paise:
        raise Conflict("Refund exceeds captured payment")
    prior_fee = sum(refund.booking_fee_paise for refund in refunds)
    fee = job.booking_fee_paise - prior_fee if refund_booking_fee else 0
    if refund_booking_fee and (fee <= 0 or amount_paise < fee):
        raise Conflict("Booking fee is already refunded or exceeds this refund")
    service_total = job.final_amount_paise - job.booking_fee_paise
    old_service = old - prior_fee
    new_service = old_service + amount_paise - fee
    if new_service > service_total:
        raise Conflict("Refund exceeds refundable service amount")
    commission = (job.commission_amount_paise * new_service + service_total // 2) // service_total - (
        job.commission_amount_paise * old_service + service_total // 2
    ) // service_total if service_total else 0
    cash = payment.method == "cash"
    await post_transfer(
        db, actor, technician_id=job.assigned_technician_id,
        technician_direction="credit" if cash else "debit",
        amount_paise=commission + fee if cash else amount_paise - fee - commission,
        entry_type="refund", reference=f"refund:{payment.id}:{reference}", job_id=job.id,
        payment_id=payment.id,
    )
    if total == payment.amount_paise:
        payment.status = job.payment_status = "refunded"
    db.add(m.PaymentRefund(
        payment_id=payment_id, recorded_by=actor.user_id, amount_paise=amount_paise,
        booking_fee_paise=fee,
        reference=reference,
    ))
    audit(db, actor, "refund:record", payment, {"refunded_paise": old},
          {"amount_paise": amount_paise, "refunded_paise": total, "reference": reference,
           "job_id": str(job.id)})
    return payment
