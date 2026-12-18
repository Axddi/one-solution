import asyncio
from datetime import timedelta

import pytest
from conftest import make_tech, marketplace
from sqlalchemy import select

from app import models as m
from app.background import (
    alert_stuck_jobs,
    auto_dispatch,
    expire_offers,
    process_outbox,
    purge_location_pings,
)
from app.domain import now


async def test_expiry_workers_reoffer_once_to_new_recipient(factory):
    at = now()
    async with factory.begin() as db:
        market = await marketplace(db)
        await make_tech(db, market.job.category_id)
        await auto_dispatch(db, market.job, at)
        first = (
            await db.scalars(
                select(m.JobDispatchOffer).where(m.JobDispatchOffer.job_id == market.job.id)
            )
        ).one()
    ctx = {"clock": lambda: at + timedelta(minutes=2), "sessions": factory}
    await asyncio.gather(expire_offers(ctx), expire_offers(ctx))
    async with factory() as db:
        offers = list(
            await db.scalars(
                select(m.JobDispatchOffer).where(m.JobDispatchOffer.job_id == market.job.id)
            )
        )
        assert len(offers) == 2
        assert [o.response for o in offers if o.id == first.id] == ["expired"]
        assert [o.response for o in offers if o.technician_id != first.technician_id] == [None]


@pytest.mark.parametrize(
    ("status", "column", "topic"),
    [
        ("awaiting_assignment", "queued_at", "job.stuck"),
        ("work_done", "work_done_at", "job.work_done_stuck"),
    ],
)
async def test_stuck_alert_notifies_once(factory, status, column, topic):
    at = now()
    async with factory.begin() as db:
        market = await marketplace(db)
        market.job.status = status
        setattr(market.job, column, at - timedelta(hours=2))
    ctx = {"clock": lambda: at, "sessions": factory}
    await alert_stuck_jobs(ctx)
    await alert_stuck_jobs(ctx)
    async with factory() as db:
        events = await db.scalars(
            select(m.OutboxEvent).where(
                m.OutboxEvent.topic == topic,
                m.OutboxEvent.payload["job_id"].astext == str(market.job.id),
            )
        )
        assert len(events.all()) == 1
        notices = await db.scalars(
            select(m.Notification).where(
                m.Notification.user_id == market.admin.id,
                m.Notification.type == topic,
                m.Notification.data["job_id"].astext == str(market.job.id),
            )
        )
        assert len(notices.all()) == 1


async def test_retention_preserves_recent_ping(factory):
    at = now()
    async with factory.begin() as db:
        market = await marketplace(db)
        for days in [59, 61]:
            db.add(
                m.TechnicianLocationPing(
                    technician_id=market.tech.id,
                    recorded_at=at - timedelta(days=days),
                    location="SRID=4326;POINT(77 28)",
                )
            )
    await purge_location_pings({"clock": lambda: at, "sessions": factory})
    async with factory() as db:
        assert list(
            await db.scalars(
                select(m.TechnicianLocationPing.recorded_at).where(
                    m.TechnicianLocationPing.technician_id == market.tech.id
                )
            )
        ) == [at - timedelta(days=59)]


async def test_outbox_retries_then_marks_failed(factory):
    at = now()

    class Unavailable:
        async def deliver(self, *args):
            raise RuntimeError("offline")

    async with factory.begin() as db:
        event = m.OutboxEvent(topic="test", payload={}, available_at=at)
        db.add(event)
    ctx = {"clock": lambda: at, "sessions": factory, "provider": Unavailable()}
    for attempt in range(1, 6):
        await process_outbox(ctx)
        async with factory() as db:
            row = await db.get(m.OutboxEvent, event.id)
            assert row.attempts == attempt
            assert (row.failed_at is not None) == (attempt == 5)
            at = row.available_at
    await process_outbox(ctx)
    async with factory() as db:
        assert (await db.get(m.OutboxEvent, event.id)).attempts == 5


async def test_attempt_cap_returns_job_to_manual_queue(factory):
    at = now()
    async with factory.begin() as db:
        market = await marketplace(db)
        limit = await db.scalar(select(m.Setting).where(m.Setting.key == "max_dispatch_attempts"))
        limit.value = 1
        await auto_dispatch(db, market.job, at)
        offer = (
            await db.scalars(
                select(m.JobDispatchOffer).where(m.JobDispatchOffer.job_id == market.job.id)
            )
        ).one()
        offer.response = "expired"
        market.job.status = "awaiting_assignment"
        await auto_dispatch(db, market.job, at)
        await auto_dispatch(db, market.job, at)
        assert market.job.status == "awaiting_assignment"
        assert market.job.manual_dispatch_at == at
        events = await db.scalars(
            select(m.OutboxEvent).where(
                m.OutboxEvent.topic == "job.needs_manual_dispatch",
                m.OutboxEvent.payload["job_id"].astext == str(market.job.id),
            )
        )
        assert len(events.all()) == 1
        await db.rollback()


@pytest.mark.parametrize(("offset", "eligible"), [(-1, True), (0, True), (1, False)])
async def test_dispatch_debt_limit_boundary(factory, offset, eligible):
    from test_money_regressions import debit

    from app.dispatch import find_eligible_technicians
    from app.domain import setting

    async with factory.begin() as db:
        market = await marketplace(db)
        limit = await setting(db, "technician_cash_debt_limit_paise")
    await debit(factory, market, limit + offset)
    async with factory() as db:
        recipients = {tech.id for tech, _ in await find_eligible_technicians(db, market.job)}
        assert (market.tech.id in recipients) is eligible
