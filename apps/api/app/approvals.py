import hmac
import secrets
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app import models as m
from app.auth import ActiveActor, Db, digest
from app.db import config
from app.domain import Conflict, audit, now, setting
from app.integrations import ConsoleNotificationProvider
from app.jobs import lock_job, transition_job
from app.policy import Actor, hidden, require, technician_id

router = APIRouter()


class RequestCode(BaseModel):
    purpose: Literal["item_approval", "job_start"]
    item_id: UUID | None = None


class Code(BaseModel):
    challenge_id: UUID
    code: str = Field(pattern=r"^[0-9]{6}$")


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = Field(min_length=10, max_length=1000)


async def authorized_job(db, job_id: UUID, actor: Actor, permission: str) -> m.Job:
    require(actor, permission)
    job = await lock_job(db, job_id)
    if actor.role == "technician" and (
        job.assigned_technician_id is None
        or await technician_id(db, actor) != job.assigned_technician_id
    ):
        raise hidden()
    return job


async def pending_item(db, job: m.Job, item_id: UUID) -> m.JobItem:
    item = await db.get(m.JobItem, item_id)
    if not item or item.job_id != job.id:
        raise hidden()
    if job.status != "awaiting_customer_approval" or item.status != "proposed":
        raise Conflict("Item is not pending")
    return item


@router.post("/jobs/{job_id}/approval-codes")
async def issue(job_id: UUID, body: RequestCode, db: Db, actor: ActiveActor):
    job = await authorized_job(db, job_id, actor, "job:request_approval_code")
    if body.purpose == "item_approval" and body.item_id:
        await pending_item(db, job, body.item_id)
    elif body.purpose != "job_start" or body.item_id or job.status != "arrived":
        raise Conflict("Invalid approval target")
    at = now()
    count = await db.scalar(
        select(func.count())
        .select_from(m.ApprovalCode)
        .where(
            m.ApprovalCode.job_id == job.id,
            m.ApprovalCode.purpose == body.purpose,
            m.ApprovalCode.created_at >= at - timedelta(minutes=10),
        )
    )
    if (count or 0) >= 3:
        raise HTTPException(429, "Approval code limit reached")
    if config().app_env not in {"test", "development"}:
        raise HTTPException(503, "SMS delivery unavailable")
    phone = (await db.scalars(select(m.User.phone).where(m.User.id == job.customer_id))).one()
    identifier, code = uuid4(), f"{secrets.randbelow(1000000):06d}"
    db.add(
        m.ApprovalCode(
            id=identifier,
            job_id=job.id,
            item_id=body.item_id,
            purpose=body.purpose,
            delivered_to_phone=phone,
            created_by=actor.user_id,
            code_hash=digest("approval", f"{identifier}:{code}"),
            expires_at=at + timedelta(seconds=await setting(db, "approval_code_ttl_seconds")),
        )
    )
    await db.flush()
    await ConsoleNotificationProvider().send_sms(phone, body.purpose, {"code": code})
    return {"challenge_id": identifier}


async def consume(db, job: m.Job, body: Code, purpose: str, item_id: UUID | None) -> bool:
    row = await db.get(m.ApprovalCode, body.challenge_id, with_for_update=True)
    if (
        not row
        or row.job_id != job.id
        or row.item_id != item_id
        or row.purpose != purpose
    ):
        return False
    if row.consumed_at:
        if hmac.compare_digest(row.code_hash, digest("approval", f"{row.id}:{body.code}")):
            raise HTTPException(403, "Approval code already consumed")
        return False
    if row.expires_at <= now() or row.attempts >= 5:
        return False
    row.attempts += 1
    if not hmac.compare_digest(row.code_hash, digest("approval", f"{row.id}:{body.code}")):
        return False
    row.consumed_at = now()
    return True


async def decide(db, job, item, actor, approved: bool, via: str, note: str | None):
    item.status = "approved" if approved else "rejected"
    item.approved_by_customer_at = now() if approved and via == "customer_code" else None
    item.approved_via, item.decision_note, item.decided_by = via, note, actor.user_id
    audit(
        db,
        actor,
        "job:item_decision",
        item,
        {"status": "proposed"},
        {"status": item.status, "via": via, "note": note},
    )
    if not await db.scalar(
        select(m.JobItem.id)
        .where(m.JobItem.job_id == job.id, m.JobItem.status == "proposed")
        .limit(1)
    ):
        await transition_job(db, job, "in_progress", actor, item_decision=True)
    return {"status": item.status}


@router.post("/jobs/{job_id}/items/{item_id}/approve-with-code")
async def approve(job_id: UUID, item_id: UUID, body: Code, db: Db, actor: ActiveActor):
    job = await authorized_job(db, job_id, actor, "job:approve_items_with_code")
    item = await pending_item(db, job, item_id)
    if not await consume(db, job, body, "item_approval", item_id):
        return JSONResponse({"detail": "Invalid approval code"}, status_code=403)
    return await decide(db, job, item, actor, True, "customer_code", None)


@router.post("/jobs/{job_id}/items/{item_id}/admin-decision")
async def override(job_id: UUID, item_id: UUID, body: Decision, db: Db, actor: ActiveActor):
    job = await authorized_job(db, job_id, actor, "job:approve_items_override")
    if len(body.note.strip()) < 10:
        raise HTTPException(422, "Decision reason too short")
    item = await pending_item(db, job, item_id)
    return await decide(
        db, job, item, actor, body.decision == "approve", "admin_override", body.note
    )


@router.post("/jobs/{job_id}/approve-start")
async def approve_start(job_id: UUID, db: Db, actor: ActiveActor):
    require(actor, "job:approve_start")
    job = await lock_job(db, job_id)
    if actor.user_id != job.customer_id:
        raise hidden()
    if job.status != "arrived":
        raise Conflict("Technician must have arrived")
    job.start_approved_via = "customer_app"
    audit(db, actor, "job:approve_start", job)
    return {"approved": True}


@router.post("/jobs/{job_id}/start")
async def start(job_id: UUID, db: Db, actor: ActiveActor, body: Code | None = None):
    job = await authorized_job(db, job_id, actor, "job:start")
    if job.status != "arrived":
        raise Conflict("Technician must have arrived")
    if not job.start_approved_via and await setting(db, "require_job_start_code"):
        if not body or not await consume(db, job, body, "job_start", None):
            return JSONResponse({"detail": "Invalid start code"}, status_code=403)
        job.start_approved_via = "customer_code"
    if job.start_approved_via:
        job.job_start_otp_hash = None
    await transition_job(db, job, "in_progress", actor)
    return {"status": job.status}
