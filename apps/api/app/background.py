import logging
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import delete, exists, select

from app import models as m
from app.db import sessions
from app.dispatch import find_eligible_technicians
from app.domain import now, setting
from app.integrations import ConsoleEventProvider


def system_transition(db, job, status, at):
    db.add(m.JobStatusEvent(job_id=job.id, from_status=job.status, to_status=status, created_at=at))
    db.add(
        m.AuditLog(
            actor_role="system",
            action="job:transition",
            entity_type="jobs",
            entity_id=job.id,
            before={"status": job.status},
            after={"status": status},
        )
    )
    job.status = status
    if status == "awaiting_assignment":
        job.queued_at = at


async def alert(db, job, topic, roles):
    data = {"job_id": str(job.id)}
    db.add(m.OutboxEvent(topic=topic, payload=data))
    users = await db.scalars(
        select(m.User.id)
        .join(m.UserRole, m.UserRole.user_id == m.User.id)
        .join(m.Role, m.Role.id == m.UserRole.role_id)
        .where(
            m.Role.name.in_(roles),
            m.UserRole.status == "active",
            m.User.status == "active",
            m.User.deleted_at.is_(None),
        )
        .distinct()
    )
    for user in users:
        db.add(
            m.Notification(user_id=user, type=topic, title=job.job_number, body=topic, data=data)
        )


async def auto_dispatch(db, job, at):
    if not await setting(db, "auto_dispatch_enabled"):
        return
    if job.status == "requested":
        system_transition(db, job, "awaiting_assignment", at)
    if job.status != "awaiting_assignment" or job.manual_dispatch_at:
        return
    previous = list(
        await db.scalars(
            select(m.JobDispatchOffer.technician_id).where(m.JobDispatchOffer.job_id == job.id)
        )
    )
    if len(previous) >= await setting(db, "max_dispatch_attempts"):
        job.manual_dispatch_at = at
        await alert(db, job, "job.needs_manual_dispatch", ["admin_super", "admin_dispatcher"])
        return
    for rank, (tech, distance) in enumerate(await find_eligible_technicians(db, job), 1):
        if tech.id in previous:
            continue
        await db.get(m.TechnicianProfile, tech.id, with_for_update=True, populate_existing=True)
        if tech.id not in {t.id for t, _ in await find_eligible_technicians(db, job)}:
            continue
        db.add(
            m.JobDispatchOffer(
                job_id=job.id,
                technician_id=tech.id,
                offered_at=at,
                expires_at=at + timedelta(seconds=await setting(db, "dispatch_accept_seconds")),
                distance_m=distance,
                rank=rank,
            )
        )
        system_transition(db, job, "offered", at)
        break


async def expire_offers(ctx):
    at = ctx.get("clock", now)()
    async with ctx.get("sessions", sessions()).begin() as db:
        overdue = select(m.JobDispatchOffer).where(
            m.JobDispatchOffer.response.is_(None), m.JobDispatchOffer.expires_at <= at
        )
        jobs = await db.scalars(
            select(m.Job)
            .where(
                m.Job.status == "offered",
                overdue.where(m.JobDispatchOffer.job_id == m.Job.id).exists(),
            )
            .order_by(m.Job.id)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        for job in jobs:
            offer = (await db.scalars(overdue.where(m.JobDispatchOffer.job_id == job.id))).one()
            offer.response, offer.responded_at = "expired", at
            system_transition(db, job, "awaiting_assignment", at)
            await auto_dispatch(db, job, at)


async def alert_stuck_jobs(ctx):
    at = ctx.get("clock", now)()
    async with ctx.get("sessions", sessions()).begin() as db:
        for status, age, marker, key, topic, roles in (
            (
                "awaiting_assignment",
                m.Job.queued_at,
                m.Job.stuck_alerted_at,
                "stuck_job_minutes",
                "job.stuck",
                ["admin_dispatcher", "admin_super"],
            ),
            (
                "work_done",
                m.Job.work_done_at,
                m.Job.work_done_alerted_at,
                "work_done_stuck_minutes",
                "job.work_done_stuck",
                ["admin_super"],
            ),
        ):
            query = select(m.Job).where(
                m.Job.status == status,
                marker.is_(None),
                age <= at - timedelta(minutes=await setting(db, key)),
            )
            if status == "work_done":
                query = query.where(
                    ~exists().where(m.Payment.job_id == m.Job.id, m.Payment.status == "captured")
                )
            for job in await db.scalars(query.limit(100).with_for_update(skip_locked=True)):
                setattr(job, marker.key, at)
                await alert(db, job, topic, roles)


async def process_outbox(ctx):
    at = ctx.get("clock", now)()
    provider = ctx.get("provider", ConsoleEventProvider())
    async with ctx.get("sessions", sessions()).begin() as db:
        rows = await db.scalars(
            select(m.OutboxEvent)
            .where(
                m.OutboxEvent.processed_at.is_(None),
                m.OutboxEvent.failed_at.is_(None),
                m.OutboxEvent.available_at <= at,
            )
            .order_by(m.OutboxEvent.available_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        for row in rows:
            row.attempts += 1
            try:
                await provider.deliver(row.id, row.topic, row.payload)
            except Exception:
                logging.getLogger(__name__).exception("Outbox delivery failed for %s", row.id)
                row.available_at = at + timedelta(seconds=2**row.attempts)
                if row.attempts >= 5:
                    row.failed_at = at
            else:
                row.processed_at = at


async def purge_location_pings(ctx):
    at = ctx.get("clock", now)()
    factory = ctx.get("sessions", sessions())
    total = 0
    async with factory.begin() as db:
        cutoff = at - timedelta(days=await setting(db, "location_ping_retention_days"))
        while True:
            rows = list(
                await db.scalars(
                    select(m.TechnicianLocationPing)
                    .where(m.TechnicianLocationPing.recorded_at < cutoff)
                    .limit(500)
                    .with_for_update(skip_locked=True)
                )
            )
            if not rows:
                break
            for row in rows:
                await db.delete(row)
            await db.flush()
            total += len(rows)
        if total:
            db.add(
                m.AuditLog(
                    actor_role="system",
                    action="location:purge",
                    entity_type="technician_location_pings",
                    entity_id=uuid4(),
                    after={"count": total},
                )
            )


async def cleanup_expired_codes(ctx):
    cutoff = ctx.get("clock", now)() - timedelta(days=7)
    async with ctx.get("sessions", sessions()).begin() as db:
        for model in (m.ApprovalCode, m.OtpChallenge):
            ids = (
                select(model.id).where(model.expires_at < cutoff).with_for_update(skip_locked=True)
            )
            await db.execute(delete(model).where(model.id.in_(ids)))
