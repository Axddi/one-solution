from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.auth import ActiveActor, Db, require_permission
from app.background import auto_dispatch
from app.domain import Conflict, audit, now
from app.jobs import create_job, lock_job, transition_job
from app.permissions import CUSTOMER, DISPATCH, SUPER, SUPPORT, TECH
from app.policy import (
    JOB_MONEY_FIELDS,
    Actor,
    hidden,
    require,
    require_customer_row,
    require_job_view,
    technician_id,
)
from app.seed import PHONE_PATTERN

router = APIRouter()
Paise = Annotated[int, Field(strict=True, ge=0, le=10**12)]
PositivePaise = Annotated[int, Field(strict=True, gt=0, le=10**12)]
OperationalStatus = Literal[
    "awaiting_assignment", "offered", "assigned", "en_route", "arrived", "in_progress",
    "awaiting_customer_approval", "completed", "cancelled", "work_done", "closed_visit_only",
]


class CustomerInput(BaseModel):
    phone: str = Field(pattern=PHONE_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    language: Literal["en", "hi"] = "en"


class Booking(BaseModel):
    customer_id: UUID | None = None
    address_id: UUID
    service_id: UUID
    source: Literal["app", "phone", "whatsapp", "walk_in"] = "app"
    payment_method: Literal["cash", "online"]
    problem_notes: str | None = Field(default=None, max_length=3000)
    scheduled_for: AwareDatetime | None = None


class AddressInput(BaseModel):
    customer_id: UUID | None = None
    label: str = Field(min_length=1, max_length=100)
    line1: str = Field(min_length=1, max_length=300)
    line2: str | None = Field(default=None, max_length=300)
    landmark: str | None = Field(default=None, max_length=300)
    city: str = Field(min_length=1, max_length=120)
    pincode: str = Field(pattern=r"^[0-9]{6}$")
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-90, le=90)


class JobTransition(BaseModel):
    status: OperationalStatus
    technician_id: UUID | None = None
    note: str | None = Field(default=None, max_length=1000)
    start_code: str | None = Field(default=None, pattern=r"^[0-9]{6}$")


class Proposal(BaseModel):
    type: Literal["labour", "part", "extra_charge"]
    description: str = Field(min_length=1, max_length=500)
    qty: int = Field(strict=True, ge=1, le=1000)
    unit_price_paise: Paise


class ItemDecision(BaseModel):
    approve: bool


def job_data(job: m.Job, actor: Actor) -> dict[str, Any]:
    live_offer_only = actor.role == TECH and job.status == "offered"
    common = {
        "id": job.id, "job_number": job.job_number, "status": job.status,
        "category_id": job.category_id, "service_id": job.service_id,
        "requested_at": job.requested_at, "scheduled_for": job.scheduled_for,
    }
    if live_offer_only:
        return {**common, "area": {"city": job.address_snapshot["city"],
                                   "pincode": job.address_snapshot["pincode"]}}
    data: dict[str, Any] = {
        **common, "customer_id": job.customer_id,
        "address": job.address_snapshot, "technician_id": job.assigned_technician_id,
        "problem_notes": job.problem_notes, "source": job.source,
        "assigned_at": job.assigned_at, "accepted_at": job.accepted_at,
        "arrived_at": job.arrived_at, "en_route_at": job.en_route_at, "started_at": job.started_at,
        "completed_at": job.completed_at, "cancelled_at": job.cancelled_at,
        "warranty_until": job.warranty_until, "work_done_at": job.work_done_at,
        "pending_outcome": job.pending_outcome, "closed_visit_only_at": job.closed_visit_only_at,
    }
    if actor.role == SUPER:
        data.update({field: getattr(job, field) for field in JOB_MONEY_FIELDS})
    if actor.role == CUSTOMER:
        data.update({field: getattr(job, field) for field in JOB_MONEY_FIELDS if field not in {
            "commission_bps_applied", "commission_rule_applied", "commission_amount_paise", "technician_earning_paise",
        }})
    if actor.role == TECH and job.status == "work_done":
        data["final_amount_paise"] = job.final_amount_paise
        data["payment_method"] = job.payment_method
    if actor.role == SUPPORT:
        data["payment_status"] = job.payment_status
    return data


@router.post("/customers", status_code=201)
async def add_phone_customer(
    body: CustomerInput, db: Db,
    actor: Annotated[Actor, Depends(require_permission("job:create"))],
) -> dict[str, UUID]:
    if actor.role not in {SUPER, DISPATCH}:
        raise HTTPException(403, "Staff role required")
    user_id = (await db.execute(insert(m.User).values(**body.model_dump())
        .on_conflict_do_nothing(index_elements=[m.User.phone]).returning(m.User.id)
    )).scalar_one_or_none()
    if user_id is None:
        user_id = await db.scalar(select(m.User.id).join(
            m.UserRole, m.UserRole.user_id == m.User.id
        ).join(m.Role, m.Role.id == m.UserRole.role_id).where(
            m.User.phone == body.phone, m.User.deleted_at.is_(None), m.User.status == "active",
            m.UserRole.status == "active", m.Role.name == CUSTOMER,
        ))
        if user_id is None:
            raise Conflict("Number is unavailable for booking")
    else:
        role_id = (await db.scalars(select(m.Role.id).where(m.Role.name == CUSTOMER))).one()
        membership = m.UserRole(user_id=user_id, role_id=role_id, status="active",
                                granted_by=actor.user_id)
        db.add_all([membership, m.CustomerProfile(user_id=user_id)])
        await db.flush()
        audit(db, actor, "user:register_role", membership,
              after={"role": CUSTOMER, "status": "active", "user_id": str(user_id)})
        user = (await db.scalars(select(m.User).where(m.User.id == user_id))).one()
        audit(db, actor, "customer:create", user)
    return {"id": user_id}


@router.post("/addresses", status_code=201)
async def add_address(body: AddressInput, db: Db, actor: ActiveActor) -> dict[str, UUID]:
    owner_id = body.customer_id or actor.user_id
    require_customer_row(actor, "address:create", owner_id)
    if not await db.scalar(select(m.User.id).join(
        m.UserRole, m.UserRole.user_id == m.User.id
    ).join(m.Role, m.Role.id == m.UserRole.role_id).where(
        m.User.id == owner_id, m.User.deleted_at.is_(None), m.User.status == "active",
        m.UserRole.status == "active", m.Role.name == CUSTOMER,
    )):
        raise hidden()
    fields = body.model_dump(exclude={"customer_id", "latitude", "longitude"})
    address = m.Address(
        user_id=owner_id, location=f"SRID=4326;POINT({body.longitude} {body.latitude})", **fields,
    )
    db.add(address)
    await db.flush()
    return {"id": address.id}


@router.get("/addresses/{address_id}")
async def view_address(address_id: UUID, db: Db, actor: ActiveActor) -> dict[str, Any]:
    require(actor, "address:view")
    address = await db.get(m.Address, address_id)
    if address is None or address.deleted_at is not None:
        raise hidden()
    require_customer_row(actor, "address:view", address.user_id)
    return {field: getattr(address, field) for field in (
        "id", "user_id", "label", "line1", "line2", "landmark", "city", "pincode", "is_default",
    )}


@router.post("/jobs", status_code=201)
async def book(body: Booking, db: Db, actor: ActiveActor) -> dict[str, Any]:
    job = await create_job(
        db, actor, customer_id=body.customer_id or actor.user_id,
        **body.model_dump(exclude={"customer_id"}),
    )
    await auto_dispatch(db, job, now())
    return job_data(job, actor)


@router.get("/jobs/{job_id}")
async def view_job(job_id: UUID, db: Db, actor: ActiveActor) -> dict[str, Any]:
    job = await db.get(m.Job, job_id)
    if job is None:
        raise hidden()
    await require_job_view(db, actor, job)
    return job_data(job, actor)


@router.post("/jobs/{job_id}/transition")
async def move_job(job_id: UUID, body: JobTransition, db: Db, actor: ActiveActor) -> dict[str, Any]:
    job = await lock_job(db, job_id)
    await require_job_view(db, actor, job)
    job = await transition_job(
        db, job, body.status, actor, technician=body.technician_id, note=body.note,
        start_code=body.start_code,
    )
    return job_data(job, actor)


@router.post("/jobs/{job_id}/offer/reject")
async def reject_offer(job_id: UUID, db: Db, actor: ActiveActor) -> dict[str, str]:
    require(actor, "job:reject_offer")
    job = await lock_job(db, job_id)
    await require_job_view(db, actor, job)
    await transition_job(db, job, "awaiting_assignment", actor, reject_offer=True)
    await auto_dispatch(db, job, now())
    return {"status": job.status}


@router.get("/jobs/{job_id}/items")
async def view_items(job_id: UUID, db: Db, actor: ActiveActor) -> list[dict[str, Any]]:
    require(actor, "job:view_items")
    job = await db.get(m.Job, job_id)
    if job is None:
        raise hidden()
    await require_job_view(db, actor, job)
    if actor.role == TECH and (
        job.assigned_technician_id is None or await technician_id(db, actor) != job.assigned_technician_id
    ):
        raise hidden()
    items = (await db.scalars(select(m.JobItem).where(
        m.JobItem.job_id == job_id
    ).order_by(m.JobItem.created_at, m.JobItem.id))).all()
    return [
        {field: getattr(item, field) for field in (
            "id", "type", "description", "qty", "unit_price_paise", "status", "approved_by_customer_at"
        )}
        for item in items
    ]


@router.post("/jobs/{job_id}/items", status_code=201)
async def propose_item(
    job_id: UUID, body: Proposal, db: Db, actor: ActiveActor,
) -> dict[str, UUID]:
    require(actor, "job:progress")
    job = await lock_job(db, job_id)
    await require_job_view(db, actor, job)
    if actor.role == TECH and (
        job.assigned_technician_id is None or await technician_id(db, actor) != job.assigned_technician_id
    ):
        raise hidden()
    if job.status not in {"in_progress", "awaiting_customer_approval"}:
        raise Conflict("Job must be in progress")
    item = m.JobItem(job_id=job.id, proposed_by=actor.user_id, **body.model_dump())
    db.add(item)
    await db.flush()
    if job.status == "in_progress":
        await transition_job(db, job, "awaiting_customer_approval", actor)
    return {"id": item.id}


@router.patch("/jobs/{job_id}/items/{item_id}")
async def decide_item(
    job_id: UUID, item_id: UUID, body: ItemDecision, db: Db, actor: ActiveActor,
) -> dict[str, str]:
    require(actor, "job:approve_items")
    job = await lock_job(db, job_id)
    if actor.user_id != job.customer_id:
        raise hidden()
    item = await db.get(m.JobItem, item_id)
    if item is None or item.job_id != job.id:
        raise hidden()
    if job.status != "awaiting_customer_approval" or item.status != "proposed":
        raise Conflict("Item is no longer open for approval")
    item.approved_via, item.decided_by = "customer_app", actor.user_id
    item.status = "approved" if body.approve else "rejected"
    item.approved_by_customer_at = now() if body.approve else None
    audit(db, actor, "job:item_decision", item, {"status": "proposed"}, {"status": item.status})
    if not await db.scalar(select(m.JobItem.id).where(
        m.JobItem.job_id == job.id, m.JobItem.status == "proposed"
    ).limit(1)):
        await transition_job(db, job, "in_progress", actor)
    return {"status": item.status}

