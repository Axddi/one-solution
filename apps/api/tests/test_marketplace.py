from datetime import timedelta

import pytest
from conftest import make_tech, marketplace
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import models as m
from app.dispatch import find_eligible_technicians
from app.domain import Conflict, now
from app.jobs import JOB_TRANSITIONS, transition_job
from app.ledger import technician_balance
from app.policy import Actor

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("method", "override", "direction", "balance", "commission", "earning"),
    [
        ("cash", None, "debit", -20_000, 20_000, 80_000),
        ("online", None, "credit", 80_000, 20_000, 80_000),
        ("cash", 1500, "debit", -15_000, 15_000, 85_000),
        ("online", 1500, "credit", 85_000, 15_000, 85_000),
    ],
)
async def test_completion(
    factory: async_sessionmaker[AsyncSession], method: str, override: int | None,
    direction: str, balance: int, commission: int, earning: int,
) -> None:
    async with factory.begin() as db:
        fixture = await marketplace(db, payment_method=method, override=override)
        job = fixture.job
        admin = Actor(fixture.admin.id, "admin_super")
        tech = Actor(fixture.tech.user_id, "technician")
        await transition_job(db, job, "awaiting_assignment", admin)
        await transition_job(db, job, "offered", admin, technician=fixture.tech.id)
        await transition_job(db, job, "assigned", tech)
        job.start_approved_via = "customer_app"
        for status in ("en_route", "arrived", "in_progress", "work_done"):
            await transition_job(db, job, status, tech)
        if method == "online":
            db.add(m.Payment(
                job_id=job.id, method="online", provider="razorpay", amount_paise=100_000,
                status="captured", idempotency_key=f"test:{job.id}",
            ))
        else:
            from app.payments import Collection, collect
            await collect(job.id, Collection(amount_paise=100_000), db, tech)
        await transition_job(db, job, "completed", tech)
        assert job.final_amount_paise == 100_000
        assert job.commission_amount_paise == commission
        assert job.technician_earning_paise == earning
        assert job.payment_status == "paid"
        assert job.accepted_at and job.arrived_at and job.completed_at
        assert job.assigned_at is not None
        assert job.requested_at <= job.assigned_at <= job.accepted_at <= job.arrived_at
        assert await technician_balance(db, fixture.tech.id) == balance
        entries = (await db.execute(select(m.LedgerEntry, m.WalletAccount.owner_type).join(
            m.WalletAccount, m.LedgerEntry.account_id == m.WalletAccount.id
        ).where(m.LedgerEntry.job_id == job.id))).all()
        assert len(entries) == 2
        assert entries[0][0].transaction_id == entries[1][0].transaction_id
        assert {owner: (row.direction, row.amount_paise) for row, owner in entries} == {
            "technician": (direction, abs(balance)),
            "platform": ("credit" if direction == "debit" else "debit", abs(balance)),
        }
        assert await db.scalar(select(m.AuditLog.id).where(m.AuditLog.entity_id == job.id,
            m.AuditLog.action == "job:transition", m.AuditLog.after["status"].astext == "completed"))
        statuses = (await db.scalars(select(m.JobStatusEvent.to_status).where(
            m.JobStatusEvent.job_id == job.id
        ))).all()
        assert set(statuses) == {
            "requested", "awaiting_assignment", "offered", "assigned", "en_route", "arrived",
            "in_progress", "work_done", "completed",
        }


@pytest.mark.parametrize(
    ("start", "end"), [(start, end) for start, targets in JOB_TRANSITIONS.items()
                        for end in sorted(targets)],
)
async def test_allowed_job_transition(
    factory: async_sessionmaker[AsyncSession], start: str, end: str,
) -> None:
    async with factory.begin() as db:
        fixture = await marketplace(db)
        job = fixture.job
        job.status = start
        job.assigned_technician_id = fixture.tech.id if start in {
            "assigned", "en_route", "arrived", "in_progress", "awaiting_customer_approval", "work_done",
        } else None
        admin = Actor(fixture.admin.id, "admin_super")
        actor = admin
        selected = fixture.tech.id
        if start == end == "assigned":
            selected = (await make_tech(db, job.category_id)).id
        if start == "offered":
            db.add(m.JobDispatchOffer(
                job_id=job.id, technician_id=fixture.tech.id, expires_at=now() + timedelta(seconds=40),
                distance_m=50, rank=1,
            ))
        if end == "awaiting_customer_approval":
            db.add(m.JobItem(
                job_id=job.id, type="extra_charge", description="Test extra", qty=1,
                unit_price_paise=1000, proposed_by=fixture.admin.id,
            ))
        if start == "awaiting_customer_approval":
            actor = Actor(fixture.customer.id, "customer")
        await db.flush()
        result = await transition_job(db, job, end, actor, technician=selected, note="Test reason")
        if end == "closed_visit_only" or (start == "arrived" and end == "cancelled"):
            assert result.status == "work_done" and result.final_amount_paise == job.visit_fee_paise
            from app.payments import Collection, collect
            await collect(job.id, Collection(amount_paise=job.final_amount_paise), db, Actor(fixture.tech.user_id, "technician"))
            await transition_job(db, job, "completed", actor)
            start = "work_done"
        assert job.status == end
        assert await db.scalar(select(m.JobStatusEvent.id).where(
            m.JobStatusEvent.job_id == job.id, m.JobStatusEvent.from_status == start,
            m.JobStatusEvent.to_status == end,
        ))


@pytest.mark.parametrize(
    ("start", "end"), [("requested", "completed"), ("completed", "requested"),
                       ("in_progress", "cancelled"), ("cancelled", "assigned")],
)
async def test_illegal_job_transition(
    factory: async_sessionmaker[AsyncSession], start: str, end: str,
) -> None:
    async with factory.begin() as db:
        fixture = await marketplace(db)
        fixture.job.status = start
        await db.flush()
        with pytest.raises(Conflict):
            await transition_job(db, fixture.job, end, Actor(fixture.admin.id, "admin_super"))


async def test_dispatch(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as db:
        fixture = await marketplace(db)
        job = fixture.job
        # Isolate dispatch candidates by assigning them a fixture-specific skill category.
        category = m.ServiceCategory(name_en=f"test {job.id}", name_hi="जाँच")
        db.add(category)
        await db.flush()
        service = m.Service(category_id=category.id, name_en="Test", name_hi="जाँच")
        db.add(service)
        await db.flush()
        job.category_id, job.service_id = category.id, service.id
        near = await make_tech(db, category.id, longitude=77.16)
        far = await make_tech(db, category.id, longitude=77.17)
        await make_tech(db, category.id, longitude=77.152, online=False)
        await make_tech(db, category.id, longitude=77.153, verified=False)
        busy = await make_tech(db, category.id, longitude=77.154, profile_status="suspended")
        other = m.Job(
            job_number=f"TEST-{job.id}", customer_id=job.customer_id, address_id=job.address_id,
            address_snapshot=job.address_snapshot, category_id=job.category_id,
            service_id=job.service_id, source="phone", created_by_user_id=fixture.admin.id,
            status="assigned", assigned_technician_id=busy.id, payment_method="cash",
        )
        db.add(other)
        await db.flush()
        for status in ("suspended", "active"):
            busy.status = status
            candidates = await find_eligible_technicians(db, job)
            assert [profile.id for profile, _ in candidates] == [near.id, far.id]
            assert 0 < candidates[0][1] < candidates[1][1]


@pytest.mark.parametrize("constraint", ["negative", "rating", "phone", "review", "ledger"])
async def test_constraints(factory: async_sessionmaker[AsyncSession], constraint: str) -> None:
    with pytest.raises(IntegrityError):
        async with factory.begin() as db:
            fixture = await marketplace(db)
            job, tech = fixture.job, fixture.tech
            if constraint == "negative":
                job.quoted_amount_paise = -1
            elif constraint == "phone":
                db.add(m.User(phone=fixture.customer.phone))
            elif constraint in {"rating", "review"}:
                fields = {"job_id": job.id, "customer_id": job.customer_id, "technician_id": tech.id}
                db.add(m.Review(**fields, rating=6 if constraint == "rating" else 5))
                if constraint == "review":
                    db.add(m.Review(**fields, rating=5))
            else:
                tx = m.LedgerTransaction(reference=f"unbalanced:{job.id}")
                db.add(tx)
                await db.flush()
                account = (await db.scalars(select(m.WalletAccount.id).where(
                    m.WalletAccount.owner_type == "platform"
                ))).one()
                db.add(m.LedgerEntry(
                    transaction_id=tx.id, account_id=account, direction="credit", amount_paise=200,
                    entry_type="commission", reference=tx.reference, job_id=job.id,
                ))
                await db.flush()  # The deferred database trigger rejects the commit.


@pytest.mark.parametrize("table", ["audit_logs", "job_status_events", "ledger_entries"])
async def test_append_only(factory: async_sessionmaker[AsyncSession], table: str) -> None:
    with pytest.raises(IntegrityError):
        async with factory.begin() as db:
            await db.execute(text(f"DELETE FROM {table} WHERE false"))


@pytest.mark.parametrize("table", ["ledger_entries", "audit_logs"])
async def test_append_only_update(factory: async_sessionmaker[AsyncSession], table: str) -> None:
    with pytest.raises(IntegrityError) as error:
        async with factory.begin() as db:
            await db.execute(text(f"UPDATE {table} SET id = id WHERE false"))
    assert "append-only" in str(error.value)
