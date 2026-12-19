from collections.abc import Awaitable
from datetime import timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from geoalchemy2.functions import ST_Covers, ST_GeogFromText
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints
from sqlalchemy import delete, exists, func, select

from app import models as m
from app.administration import transition_technician
from app.api_jobs import job_data
from app.auth import RATE_SCRIPT, ActiveActor, Db, redis_client
from app.dispatch import BUSY
from app.domain import Conflict, audit, now, setting
from app.jobs import lock_job, transition_job
from app.ledger import technician_balance
from app.permissions import ADMINS, CUSTOMER, DISPATCH, TECH
from app.policy import hidden, require, technician_id

router = APIRouter()
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ReasonBody(BaseModel):
    reason: Reason


class Waiver(BaseModel):
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=1000)]


@router.post("/jobs/{job_id}/waive-fee")
async def waive(job_id: UUID, body: Waiver, db: Db, actor: ActiveActor):
    require(actor, "job:waive_fee")
    job = await lock_job(db, job_id)
    if (
        job.status != "work_done"
        or job.pending_outcome not in ("closed_visit_only", "cancelled")
        or not job.final_amount_paise
    ):
        raise Conflict("An unpaid closure fee is required")
    orders = await db.scalars(select(m.Payment).where(m.Payment.job_id == job.id))
    for order in orders:
        if order.status in ("captured", "refunded"):
            raise Conflict("Fee already collected")
        if order.status in ("pending", "created"):
            order.status = "failed"
    old = job.final_amount_paise
    job.status = job.pending_outcome
    setattr(job, job.status + "_at", now())
    job.final_amount_paise = 0
    job.booking_fee_paise = 0
    job.cancellation_fee_paise = 0
    job.commission_amount_paise = 0
    job.technician_earning_paise = 0
    db.add(
        m.JobStatusEvent(
            job_id=job.id,
            from_status="work_done",
            to_status=job.status,
            actor_user_id=actor.user_id,
            note=body.note,
        )
    )
    audit(
        db, actor, "job:waive_fee", job, {"fee_paise": old}, {"fee_paise": 0, "reason": body.note}
    )
    return job_data(job, actor)


@router.get("/categories")
async def categories(db: Db, actor: ActiveActor):
    require(actor, "catalog:view")
    return (
        (
            await db.execute(
                select(
                    m.ServiceCategory.id,
                    m.ServiceCategory.name_hi,
                    m.ServiceCategory.name_en,
                    m.ServiceCategory.icon,
                )
                .where(m.ServiceCategory.is_active)
                .order_by(m.ServiceCategory.sort_order, m.ServiceCategory.id)
            )
        )
        .mappings()
        .all()
    )


@router.get("/categories/{category_id}/services")
async def services(category_id: UUID, db: Db, actor: ActiveActor):
    require(actor, "catalog:view")
    at = now()
    fields = [m.Service.id, m.Service.name_en, m.Service.name_hi]
    query = (
        select(*fields)
        .join(m.ServiceCategory)
        .join(m.ServicePrice)
        .where(
            m.Service.category_id == category_id,
            m.ServiceCategory.is_active,
            m.Service.is_active,
            m.ServicePrice.effective_from <= at,
            (m.ServicePrice.effective_to.is_(None)) | (m.ServicePrice.effective_to > at),
        )
        .distinct(m.Service.id)
        .order_by(m.Service.id, m.ServicePrice.effective_from.desc())
    )
    if actor.role != DISPATCH:
        query = query.add_columns(m.ServicePrice.price_paise, m.ServicePrice.visit_fee_paise)
    return (await db.execute(query)).mappings().all()


@router.get("/service-area/check")
async def area(
    db: Db,
    actor: ActiveActor,
    lat: Annotated[float, Query(ge=-90, le=90)],
    lng: Annotated[float, Query(ge=-180, le=180)],
):
    require(actor, "catalog:view")
    return {
        "covered": await db.scalar(
            select(
                exists().where(
                    m.ServiceArea.is_active,
                    ST_Covers(
                        m.ServiceArea.boundary, ST_GeogFromText(f"SRID=4326;POINT({lng} {lat})")
                    ),
                )
            )
        )
    }


@router.get("/jobs")
async def jobs(
    db: Db,
    actor: ActiveActor,
    status: str | None = None,
    date_from: AwareDatetime | None = None,
    date_to: AwareDatetime | None = None,
    technician: UUID | None = None,
    customer_phone: str | None = None,
    cursor: UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
):
    require(actor, "job:list")
    query = select(m.Job)
    if actor.role == CUSTOMER:
        query = query.where(m.Job.customer_id == actor.user_id)
    if actor.role == TECH:
        own = await technician_id(db, actor)
        if own is None:
            raise hidden()
        query = query.where(
            (m.Job.assigned_technician_id == own)
            | exists().where(
                m.JobDispatchOffer.job_id == m.Job.id,
                m.JobDispatchOffer.technician_id == own,
                m.JobDispatchOffer.response.is_(None),
                m.JobDispatchOffer.expires_at > now(),
            )
        )
    if status:
        query = query.where(m.Job.status == status)
    if date_from:
        query = query.where(m.Job.created_at >= date_from)
    if date_to:
        query = query.where(m.Job.created_at < date_to)
    if technician:
        query = query.where(m.Job.assigned_technician_id == technician)
    if customer_phone:
        query = query.where(
            m.Job.customer_id
            == select(m.User.id).where(m.User.phone == customer_phone).scalar_subquery()
        )
    if cursor:
        query = query.where(m.Job.id > cursor)
    rows = list(await db.scalars(query.order_by(m.Job.id).limit(limit + 1)))
    return {
        "items": [job_data(j, actor) for j in rows[:limit]],
        "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
    }


@router.post("/jobs/{job_id}/accept")
async def accept(job_id: UUID, db: Db, actor: ActiveActor):
    require(actor, "job:accept")
    job = await lock_job(db, job_id)
    if job.status != "offered":
        raise hidden()
    return job_data(await transition_job(db, job, "assigned", actor), actor)


@router.post("/jobs/{job_id}/release")
async def release(job_id: UUID, body: ReasonBody, db: Db, actor: ActiveActor):
    require(actor, "job:release")
    job = await lock_job(db, job_id)
    tech = await own_profile(db, actor)
    if job.assigned_technician_id != tech.id:
        raise hidden()
    if job.status not in ("assigned", "en_route", "arrived"):
        raise Conflict("Work already started or job closed")
    at = now()
    db.add(
        m.JobStatusEvent(
            job_id=job.id,
            from_status=job.status,
            to_status="awaiting_assignment",
            actor_user_id=actor.user_id,
            note=body.reason,
        )
    )
    audit(db, actor, "job:release", job, {"status": job.status}, {"reason": body.reason})
    job.assigned_technician_id = job.assigned_at = job.accepted_at = job.en_route_at = (
        job.arrived_at
    ) = None
    job.status, job.queued_at = "awaiting_assignment", at
    tech.release_count += 1
    return job_data(job, actor)


async def own_profile(db, actor):
    profile = await db.scalar(
        select(m.TechnicianProfile)
        .where(m.TechnicianProfile.user_id == actor.user_id)
        .with_for_update()
    )
    if profile is None:
        raise hidden()
    return profile


async def throttle(actor, action, maximum):
    count = await cast(
        Awaitable[int],
        redis_client().eval(RATE_SCRIPT, 1, f"one-solution:{action}:{actor.user_id}", 60),
    )
    if count > maximum:
        raise HTTPException(429, "Request limit reached")


@router.get("/customers/lookup")
async def lookup(phone: str, db: Db, actor: ActiveActor):
    require(actor, "customer:lookup")
    await throttle(actor, "lookup", 30)
    user = await db.scalar(
        select(m.User)
        .join(m.UserRole, m.UserRole.user_id == m.User.id)
        .join(m.Role, m.Role.id == m.UserRole.role_id)
        .where(
            m.User.phone == phone,
            m.User.deleted_at.is_(None),
            m.Role.name == CUSTOMER,
            m.UserRole.status == "active",
        )
    )
    if user is None:
        raise hidden()
    audit(db, actor, "customer:lookup", user)
    addresses = await db.execute(
        select(m.Address.id, m.Address.label, m.Address.city, m.Address.line1).where(
            m.Address.user_id == user.id, m.Address.deleted_at.is_(None)
        )
    )
    recent = await db.scalars(
        select(m.Job).where(m.Job.customer_id == user.id).order_by(m.Job.created_at.desc()).limit(5)
    )
    return {
        "id": user.id,
        "name": user.name,
        "addresses": addresses.mappings().all(),
        "jobs": [job_data(j, actor) for j in recent],
    }


class ReviewBody(BaseModel):
    rating: int = Field(strict=True, ge=1, le=5)
    comment: str | None = None


@router.post("/jobs/{job_id}/review", status_code=201)
async def review(job_id: UUID, body: ReviewBody, db: Db, actor: ActiveActor):
    require(actor, "review:create")
    job = await lock_job(db, job_id)
    if job.customer_id != actor.user_id:
        raise hidden()
    if job.status != "completed" or job.assigned_technician_id is None:
        raise Conflict("Review requires a completed job")
    profile = await db.get(m.TechnicianProfile, job.assigned_technician_id, with_for_update=True)
    assert profile is not None
    row = m.Review(
        job_id=job.id, technician_id=profile.id, customer_id=actor.user_id, **body.model_dump()
    )
    db.add(row)
    profile.rating_avg, profile.rating_count = (
        await db.execute(
            select(func.avg(m.Review.rating), func.count()).where(
                m.Review.technician_id == profile.id
            )
        )
    ).one()
    return {"id": row.id}


class ComplaintBody(BaseModel):
    type: Reason
    description: Reason


@router.post("/jobs/{job_id}/complaints", status_code=201)
async def create_complaint(job_id: UUID, body: ComplaintBody, db: Db, actor: ActiveActor):
    require(actor, "complaint:create")
    job = await lock_job(db, job_id)
    if (
        actor.role == CUSTOMER
        and actor.user_id != job.customer_id
        or actor.role == TECH
        and (
            not job.assigned_technician_id
            or job.assigned_technician_id != await technician_id(db, actor)
        )
        or actor.role in ADMINS
        and job.source != "phone"
    ):
        raise hidden()
    row = m.Complaint(job_id=job.id, raised_by=actor.user_id, **body.model_dump())
    db.add(row)
    await db.flush()
    return {"id": row.id}


@router.get("/complaints")
async def complaints(db: Db, actor: ActiveActor):
    require(actor, "complaint:manage")
    return (
        (
            await db.execute(
                select(
                    m.Complaint.id,
                    m.Complaint.job_id,
                    m.Complaint.description,
                    m.Complaint.status,
                    m.Complaint.type,
                ).order_by(m.Complaint.created_at.desc())
            )
        )
        .mappings()
        .all()
    )


class Document(BaseModel):
    type: Literal["aadhaar", "pan", "photo", "certificate", "other"]
    storage_key: Reason
    id_last_four: str | None = Field(default=None, pattern=r"^[0-9]{4}$")


class Application(BaseModel):
    display_name: Reason
    skills: set[UUID] = Field(min_length=1)
    documents: list[Document]


@router.post("/technicians/apply", status_code=201)
async def apply(body: Application, db: Db, actor: ActiveActor):
    require(actor, "technician:apply")
    await db.get(m.User, actor.user_id, with_for_update=True)
    role = (await db.scalars(select(m.Role).where(m.Role.name == TECH))).one()
    membership = await db.scalar(
        select(m.UserRole).where(m.UserRole.user_id == actor.user_id, m.UserRole.role_id == role.id)
    )
    if membership and membership.status != "pending":
        raise Conflict("Technician membership already decided")
    profile = await db.scalar(
        select(m.TechnicianProfile)
        .where(m.TechnicianProfile.user_id == actor.user_id)
        .with_for_update()
    )
    if profile and profile.status != "onboarding":
        raise Conflict("Application already submitted")
    if not membership:
        membership = m.UserRole(user_id=actor.user_id, role_id=role.id, status="pending")
        db.add(membership)
        await db.flush()
        audit(db, actor, "technician:apply", membership, after={"status": "pending"})
    if not profile:
        profile = m.TechnicianProfile(user_id=actor.user_id)
        db.add(profile)
    profile.display_name, profile.status = body.display_name, "pending_approval"
    await db.flush()
    for skill in body.skills:
        db.add(m.TechnicianSkill(technician_id=profile.id, category_id=skill))
    for doc in body.documents:
        db.add(m.TechnicianDocument(technician_id=profile.id, **doc.model_dump()))
    return {"id": profile.id, "status": profile.status}


class Availability(BaseModel):
    is_online: bool


@router.put("/technicians/me/availability")
async def availability(body: Availability, db: Db, actor: ActiveActor):
    require(actor, "technician:set_availability")
    profile = await own_profile(db, actor)
    if profile.status != "active":
        raise Conflict("Profile must be active")
    if await technician_balance(db, profile.id) < -await setting(
        db, "technician_cash_debt_limit_paise"
    ):
        raise Conflict("Cash debt exceeds the limit")
    profile.is_online = body.is_online
    return {"is_online": profile.is_online}


class Ping(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0)
    recorded_at: AwareDatetime


class LocationBatch(BaseModel):
    pings: list[Ping] = Field(min_length=1, max_length=50)


@router.post("/technicians/me/location")
async def location(body: LocationBatch, db: Db, actor: ActiveActor):
    require(actor, "technician:send_location")
    profile = await own_profile(db, actor)
    if profile.status != "active":
        raise Conflict("Profile must be active")
    await throttle(actor, "location", 30)
    at = now()
    for ping in body.pings:
        if not at - timedelta(minutes=10) <= ping.recorded_at <= at:
            raise HTTPException(422, "Location timestamp outside accepted window")
        point = f"SRID=4326;POINT({ping.lng} {ping.lat})"
        db.add(
            m.TechnicianLocationPing(
                technician_id=profile.id,
                recorded_at=ping.recorded_at,
                accuracy_m=ping.accuracy_m,
                location=point,
            )
        )
        if profile.last_location_at is None or ping.recorded_at > profile.last_location_at:
            profile.last_location_at, profile.current_location = ping.recorded_at, point
    return {"received": len(body.pings)}


@router.get("/technicians/me/jobs/active")
async def active_jobs(db: Db, actor: ActiveActor):
    require(actor, "technician:active_jobs")
    profile = await own_profile(db, actor)
    rows = await db.scalars(
        select(m.Job).where(m.Job.assigned_technician_id == profile.id, m.Job.status.in_(BUSY))
    )
    return [job_data(job, actor) for job in rows]


class Installation(BaseModel):
    id: UUID
    platform: Literal["android", "ios", "other"]
    app_version: Reason
    fcm_token: str | None = None


@router.post("/devices")
async def register(body: Installation, db: Db, actor: ActiveActor):
    require(actor, "device:register")
    row = await db.get(m.Device, body.id, with_for_update=True)
    if row and row.user_id != actor.user_id:
        raise hidden()
    if row is None:
        row = m.Device(id=body.id, user_id=actor.user_id)
        db.add(row)
    row.platform, row.app_version, row.fcm_token, row.last_seen_at = (
        body.platform,
        body.app_version,
        body.fcm_token,
        now(),
    )
    return {"id": row.id}


@router.delete("/devices/{device_id}")
async def unregister(device_id: UUID, db: Db, actor: ActiveActor):
    require(actor, "device:register")
    row = await db.get(m.Device, device_id, with_for_update=True)
    if row is None or row.user_id != actor.user_id:
        raise hidden()
    await db.execute(delete(m.RefreshToken).where(m.RefreshToken.device_id == device_id))
    await db.delete(row)
    return {"removed": True}


class Commission(BaseModel):
    bps: int | None = Field(ge=0, le=5000, strict=True)


@router.patch("/technicians/{profile_id}/commission")
async def commission(profile_id: UUID, body: Commission, db: Db, actor: ActiveActor):
    require(actor, "technician:set_commission")
    profile = await db.get(m.TechnicianProfile, profile_id, with_for_update=True)
    if profile is None:
        raise hidden()
    audit(
        db,
        actor,
        "technician:set_commission",
        profile,
        {"bps": profile.commission_bps_override},
        {"bps": body.bps},
    )
    profile.commission_bps_override = body.bps
    return {"bps": body.bps}


@router.post("/technicians/{profile_id}/suspend")
async def suspend(profile_id: UUID, body: ReasonBody, db: Db, actor: ActiveActor):
    require(actor, "technician:suspend")
    profile = await transition_technician(db, actor, profile_id, "suspended", body.reason)
    return {"status": profile.status}


@router.post("/technicians/{profile_id}/reinstate")
async def reinstate(profile_id: UUID, body: ReasonBody, db: Db, actor: ActiveActor):
    require(actor, "technician:suspend")
    profile = await db.get(m.TechnicianProfile, profile_id, with_for_update=True)
    if profile is None:
        raise hidden()
    if profile.status != "suspended":
        raise Conflict("Only suspended technicians may be reinstated")
    await transition_technician(db, actor, profile_id, "active", body.reason)
    return {"status": profile.status}
