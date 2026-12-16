import hmac
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from geoalchemy2 import Geometry
from geoalchemy2.functions import ST_Covers, ST_X, ST_Y
from sqlalchemy import cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.auth import digest
from app.commission import CommissionRules, commission_amount, resolve_commission_bps
from app.dispatch import find_eligible_technicians
from app.domain import Conflict, audit, now, setting
from app.ledger import post_transfer
from app.permissions import CUSTOMER, TECH
from app.policy import Actor, hidden, require, technician_id

JOB_TRANSITIONS = {
    "requested": {"awaiting_assignment", "cancelled"},
    "awaiting_assignment": {"offered", "assigned", "cancelled"},
    "offered": {"awaiting_assignment", "assigned", "cancelled"},
    "assigned": {"assigned", "en_route", "cancelled"},
    "en_route": {"arrived", "cancelled"},
    "arrived": {"in_progress", "cancelled"},
    "in_progress": {"awaiting_customer_approval", "completed"},
    "awaiting_customer_approval": {"in_progress"},
    "completed": set(),
    "cancelled": set(),
}
JOB_TIMESTAMPS = {
    "assigned": "assigned_at", "en_route": "en_route_at", "arrived": "arrived_at",
    "in_progress": "started_at", "awaiting_customer_approval": "approval_requested_at",
    "completed": "completed_at", "cancelled": "cancelled_at",
}


async def create_job(
    db: AsyncSession, actor: Actor, *, customer_id: UUID, address_id: UUID, service_id: UUID,
    source: str, payment_method: str, problem_notes: str | None, scheduled_for: datetime | None,
) -> m.Job:
    require(actor, "job:create")
    if actor.role == CUSTOMER and (actor.user_id != customer_id or source != "app"):
        raise hidden()
    customer = await db.scalar(select(m.User.id).join(
        m.UserRole, m.UserRole.user_id == m.User.id
    ).join(m.Role, m.Role.id == m.UserRole.role_id).where(
        m.User.id == customer_id, m.User.status == "active", m.User.deleted_at.is_(None),
        m.UserRole.status == "active", m.Role.name == "customer",
    ))
    if customer is None:
        raise hidden()
    point = cast(m.Address.location, Geometry("POINT", srid=4326, spatial_index=False))
    row = (await db.execute(select(m.Address, ST_X(point), ST_Y(point)).where(
        m.Address.id == address_id, m.Address.user_id == customer_id, m.Address.deleted_at.is_(None)
    ))).one_or_none()
    if row is None:
        raise hidden()
    address, longitude, latitude = row
    in_area = await db.scalar(select(m.ServiceArea.id).where(
        m.ServiceArea.is_active.is_(True), ST_Covers(m.ServiceArea.boundary, address.location)
    ).limit(1))
    if in_area is None:
        raise Conflict("Address is outside the service area")
    service = await db.scalar(select(m.Service).join(
        m.ServiceCategory, m.ServiceCategory.id == m.Service.category_id
    ).where(
        m.Service.id == service_id, m.Service.is_active.is_(True),
        m.ServiceCategory.is_active.is_(True),
    ).with_for_update(of=m.Service))
    if service is None:
        raise hidden()
    at = now()
    price = await db.scalar(select(m.ServicePrice).where(
        m.ServicePrice.service_id == service_id, m.ServicePrice.effective_from <= at,
        (m.ServicePrice.effective_to.is_(None) | (m.ServicePrice.effective_to > at)),
    ).order_by(m.ServicePrice.effective_from.desc()).limit(1))
    if price is None:
        raise Conflict("Service has no current price")
    sequence = (await db.scalars(select(m.job_number_sequence.next_value()))).one()
    job = m.Job(
        job_number=f"OS-{at.year}-{sequence:06d}", category_id=service.category_id,
        customer_id=customer_id, address_id=address_id, service_id=service_id,
        source=source, payment_method=payment_method, problem_notes=problem_notes,
        scheduled_for=scheduled_for, created_by_user_id=actor.user_id,
        visit_fee_paise=price.visit_fee_paise, quoted_amount_paise=price.price_paise,
        requested_at=at,
        address_snapshot={
            "line1": address.line1, "line2": address.line2, "landmark": address.landmark,
            "label": address.label, "city": address.city, "pincode": address.pincode,
            "longitude": longitude, "latitude": latitude,
        },
    )
    db.add(job)
    await db.flush()
    db.add(m.JobStatusEvent(job_id=job.id, to_status="requested", actor_user_id=actor.user_id))
    audit(db, actor, "job:create", job, after={"status": "requested", "source": source})
    return job


async def lock_job(db: AsyncSession, job_id: UUID) -> m.Job:
    job = await db.get(m.Job, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise hidden()
    return job


async def open_offer(db: AsyncSession, job_id: UUID) -> m.JobDispatchOffer | None:
    return await db.scalar(select(m.JobDispatchOffer).where(
        m.JobDispatchOffer.job_id == job_id, m.JobDispatchOffer.response.is_(None)
    ))


async def eligible(
    db: AsyncSession, job: m.Job, selected: UUID
) -> tuple[m.TechnicianProfile, int, Decimal]:
    technician = await db.get(m.TechnicianProfile, selected, with_for_update=True,
                              populate_existing=True)
    if technician is not None:
        for rank, (candidate, distance) in enumerate(await find_eligible_technicians(db, job), 1):
            if candidate.id == technician.id:
                return candidate, rank, distance
    raise Conflict("Technician is unavailable or ineligible")


async def transition_job(
    db: AsyncSession, job: m.Job, to_status: str, actor: Actor, *,
    technician: UUID | None = None, note: str | None = None, location: str | None = None,
    reject_offer: bool = False, start_code: str | None = None,
) -> m.Job:
    job = await lock_job(db, job.id)
    previous = job.status
    if to_status not in JOB_TRANSITIONS[previous]:
        raise Conflict(f"Cannot transition from {previous} to {to_status}")
    at = now()
    before = {"status": previous, "technician_id": str(job.assigned_technician_id or "")}

    if to_status == "cancelled":
        require(actor, "job:cancel")
        if actor.role == CUSTOMER and actor.user_id != job.customer_id:
            raise hidden()
        job.cancelled_by, job.cancellation_reason = actor.user_id, note
        offer = await open_offer(db, job.id)
        if offer is not None:
            offer.response, offer.responded_at = "withdrawn", at
    elif to_status in {"awaiting_assignment", "offered", "assigned"}:
        await change_dispatch(db, job, to_status, actor, technician, at, reject_offer)
    elif previous == "awaiting_customer_approval":
        require(actor, "job:approve_items")
        if job.customer_id != actor.user_id:
            raise hidden()
        if await db.scalar(select(m.JobItem.id).where(
            m.JobItem.job_id == job.id, m.JobItem.status == "proposed"
        ).limit(1)):
            raise Conflict("Decide all proposed charges first")
    else:
        require(actor, "job:progress")
        if actor.role == TECH and (
            job.assigned_technician_id is None
            or await technician_id(db, actor) != job.assigned_technician_id
        ):
            raise hidden()
        if to_status == "en_route" and job.accepted_at is None and actor.role == TECH:
            job.accepted_at = at
        if to_status == "in_progress" and job.job_start_otp_hash is not None:
            given_hash = digest("job-start", f"{job.id}:{start_code or ''}")
            if not hmac.compare_digest(job.job_start_otp_hash, given_hash):
                raise HTTPException(403, "Invalid job start code")
            job.job_start_otp_hash = None
        if to_status == "awaiting_customer_approval":
            if not await db.scalar(select(m.JobItem.id).where(
                m.JobItem.job_id == job.id, m.JobItem.status == "proposed"
            ).limit(1)):
                raise Conflict("No proposed items")
        if to_status == "completed":
            await complete_job(db, job, actor, at)

    timestamp = JOB_TIMESTAMPS.get(to_status)
    if timestamp is not None and (to_status != "in_progress" or job.started_at is None):
        setattr(job, timestamp, at)
    job.status = to_status
    db.add(m.JobStatusEvent(
        job_id=job.id, from_status=previous, to_status=to_status, actor_user_id=actor.user_id,
        note=note, location=location,
    ))
    audit(db, actor, "job:transition", job, before, {
        "status": to_status, "technician_id": str(job.assigned_technician_id or ""),
    })
    return job


async def change_dispatch(
    db: AsyncSession, job: m.Job, status: str, actor: Actor, selected: UUID | None, at: datetime,
    reject_offer: bool,
) -> None:
    offer = await open_offer(db, job.id)
    if reject_offer and status == "awaiting_assignment":
        require(actor, "job:reject_offer")
        if offer is None or offer.technician_id != await technician_id(db, actor):
            raise hidden()
        if offer.expires_at <= at:
            raise Conflict("Offer expired")
        offer.response, offer.responded_at = "rejected", at
        return
    if actor.role == TECH and status == "assigned":
        if (offer is None or offer.expires_at <= at
                or offer.technician_id != await technician_id(db, actor)):
            raise hidden()
        selected = offer.technician_id
    else:
        require(actor, "job:assign")
    if status == "awaiting_assignment":
        if offer is not None:
            offer.response = "expired" if offer.expires_at <= at else "withdrawn"
            offer.responded_at = at
        return
    if status == "offered" and selected is None:
        previously_offered = set(await db.scalars(select(m.JobDispatchOffer.technician_id).where(
            m.JobDispatchOffer.job_id == job.id
        )))
        selected = next((
            candidate.id for candidate, _ in await find_eligible_technicians(db, job)
            if candidate.id not in previously_offered
        ), None)
        if selected is None:
            raise Conflict("No eligible technician remains")
    if selected is None:
        raise HTTPException(422, "Select a technician")
    candidate, rank, distance = await eligible(db, job, selected)
    if status == "offered":
        seconds = await setting(db, "dispatch_accept_seconds")
        db.add(m.JobDispatchOffer(
            job_id=job.id, technician_id=candidate.id, offered_at=at,
            expires_at=at + timedelta(seconds=seconds), distance_m=distance, rank=rank,
        ))
        return
    if job.status == "assigned" and job.assigned_technician_id == selected:
        raise Conflict("Job is already assigned to this technician")
    if offer is not None:
        offer.response = (
            "expired" if offer.expires_at <= at else
            "accepted" if offer.technician_id == selected else "withdrawn"
        )
        offer.responded_at = at
    job.assigned_technician_id = selected
    job.accepted_at = at if offer is not None and offer.response == "accepted" else None


async def complete_job(db: AsyncSession, job: m.Job, actor: Actor, at: datetime) -> None:
    if job.assigned_technician_id is None:
        raise Conflict("Job has no assigned technician")
    technician = (await db.scalars(select(m.TechnicianProfile).where(
        m.TechnicianProfile.id == job.assigned_technician_id
    ))).one()
    category = (await db.scalars(select(m.ServiceCategory).where(
        m.ServiceCategory.id == job.category_id
    ))).one()
    items = (await db.scalars(select(m.JobItem).where(m.JobItem.job_id == job.id))).all()
    if any(item.status == "proposed" for item in items):
        raise Conflict("Decide all proposed charges first")
    job.extra_charges_total_paise = sum(
        item.qty * item.unit_price_paise for item in items
        if item.status == "approved" and item.approved_by_customer_at is not None
    )
    job.final_amount_paise = (
        job.quoted_amount_paise + job.visit_fee_paise + job.extra_charges_total_paise
        - job.discount_paise
    )
    if job.final_amount_paise < 0:
        raise Conflict("Discount exceeds job total")
    bps = resolve_commission_bps(technician, CommissionRules(
        category.default_commission_bps, await setting(db, "global_commission_bps")
    ))
    job.commission_bps_applied = bps
    job.commission_amount_paise = commission_amount(job.final_amount_paise, bps)
    job.technician_earning_paise = job.final_amount_paise - job.commission_amount_paise
    job.warranty_until = at + timedelta(days=await setting(db, "warranty_days"))
    payment = await capture_for_completion(db, job)
    job.payment_status = "paid"
    if payment is not None:
        cash = job.payment_method == "cash"
        await post_transfer(
            db, actor, technician_id=technician.id, technician_direction="debit" if cash else "credit",
            amount_paise=job.commission_amount_paise if cash else job.technician_earning_paise,
            entry_type="commission" if cash else "job_earning", reference=f"job:{job.id}:complete",
            job_id=job.id, payment_id=payment.id,
        )


async def capture_for_completion(db: AsyncSession, job: m.Job) -> m.Payment | None:
    captures = (await db.scalars(select(m.Payment).where(
        m.Payment.job_id == job.id, m.Payment.status == "captured"
    ).with_for_update())).all()
    if captures:
        if (len(captures) != 1 or captures[0].amount_paise != job.final_amount_paise
                or captures[0].method != job.payment_method
                or (job.payment_method == "cash"
                    and captures[0].collected_by_technician_id != job.assigned_technician_id)):
            raise Conflict("Captured payment does not match job total, method or technician")
        return captures[0]
    if job.final_amount_paise == 0:
        return None
    if job.payment_method == "online":
        raise Conflict("Online payment must be captured before completion")
    payment = m.Payment(
        job_id=job.id, method="cash", provider="cash", status="captured",
        amount_paise=job.final_amount_paise, idempotency_key=f"job:{job.id}:cash",
        collected_by_technician_id=job.assigned_technician_id,
    )
    db.add(payment)
    await db.flush()
    return payment
