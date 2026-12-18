import pytest
from conftest import make_user, marketplace
from sqlalchemy import select
from test_access import headers

from app import models as m


@pytest.mark.parametrize("outcome", ["cancelled", "closed_visit_only"])
async def test_fee_waiver_closes_without_technician_earning_or_debt(factory, client, outcome):
    async with factory.begin() as db:
        market = await marketplace(db)
        job = market.job
        job.status, job.pending_outcome, job.final_amount_paise = "work_done", outcome, 19900
        job.assigned_technician_id = market.tech.id
    response = await client.post(
        f"/jobs/{job.id}/waive-fee",
        json={"note": "Customer courtesy waiver"},
        headers=headers(market.admin.id, "admin_super"),
    )
    assert response.status_code == 200, response.text
    async with factory() as db:
        closed = await db.get(m.Job, job.id)
        assert closed.status == outcome
        assert (
            closed.final_amount_paise
            == closed.commission_amount_paise
            == closed.technician_earning_paise
            == 0
        )
        assert not (
            await db.scalars(select(m.LedgerEntry.id).where(m.LedgerEntry.job_id == job.id))
        ).all()
        log = (
            await db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.entity_id == job.id, m.AuditLog.action == "job:waive_fee"
                )
            )
        ).one()
        assert log.before == {"fee_paise": 19900}
        assert log.actor_user_id == market.admin.id


async def test_customer_cannot_review_another_job(factory, client):
    async with factory.begin() as db:
        market = await marketplace(db)
        stranger = await make_user(db, "customer")
        market.job.status, market.job.assigned_technician_id = "completed", market.tech.id
    response = await client.post(
        f"/jobs/{market.job.id}/review",
        json={"rating": 5},
        headers=headers(stranger.id, "customer"),
    )
    assert response.status_code == 404


async def test_dispatcher_catalog_omits_money(factory, client):
    async with factory.begin() as db:
        market = await marketplace(db)
        dispatcher = await make_user(db, "admin_dispatcher")
    response = await client.get(
        f"/categories/{market.job.category_id}/services",
        headers=headers(dispatcher.id, "admin_dispatcher"),
    )
    assert response.status_code == 200, response.text
    assert response.json()
    assert set(response.json()[0]) == {"id", "name_en", "name_hi"}


async def test_release_excludes_technician_and_audits(factory, client):
    from app.dispatch import find_eligible_technicians

    async with factory.begin() as db:
        market = await marketplace(db)
        market.job.status, market.job.assigned_technician_id = "assigned", market.tech.id
    response = await client.post(
        f"/jobs/{market.job.id}/release",
        json={"reason": "Vehicle breakdown"},
        headers=headers(market.tech.user_id, "technician"),
    )
    assert response.status_code == 200, response.text
    async with factory() as db:
        job = await db.get(m.Job, market.job.id)
        assert job.status == "awaiting_assignment"
        assert job.assigned_technician_id is None
        assert market.tech.id not in {
            tech.id for tech, _ in await find_eligible_technicians(db, job)
        }
        assert (await db.get(m.TechnicianProfile, market.tech.id)).release_count == 1
        assert await db.scalar(
            select(m.AuditLog.id).where(
                m.AuditLog.entity_id == job.id, m.AuditLog.action == "job:release"
            )
        )


async def test_commission_edit_audit(factory, client):
    async with factory.begin() as db:
        market = await marketplace(db)
    response = await client.patch(
        f"/technicians/{market.tech.id}/commission",
        json={"bps": 1250},
        headers=headers(market.admin.id, "admin_super"),
    )
    assert response.status_code == 200
    async with factory() as db:
        row = (
            await db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.entity_id == market.tech.id,
                    m.AuditLog.action == "technician:set_commission",
                )
            )
        ).one()
        assert row.after == {"bps": 1250}
        assert row.actor_user_id == market.admin.id


async def test_phone_lookup_is_audited(factory, client):
    async with factory.begin() as db:
        market = await marketplace(db)
    response = await client.get(
        "/customers/lookup",
        params={"phone": market.customer.phone},
        headers=headers(market.admin.id, "admin_super"),
    )
    assert response.status_code == 200, response.text
    assert response.json()["jobs"][0]["id"] == str(market.job.id)
    async with factory() as db:
        assert await db.scalar(
            select(m.AuditLog.id).where(
                m.AuditLog.entity_id == market.customer.id,
                m.AuditLog.action == "customer:lookup",
                m.AuditLog.actor_user_id == market.admin.id,
            )
        )


async def test_suspension_withdraws_live_offer_and_audits(factory, client):
    from datetime import timedelta

    from app.domain import now

    async with factory.begin() as db:
        market = await marketplace(db)
        market.job.status = "offered"
        at = now()
        db.add(
            m.JobDispatchOffer(
                job_id=market.job.id,
                technician_id=market.tech.id,
                offered_at=at,
                expires_at=at + timedelta(seconds=40),
                distance_m=10,
                rank=1,
            )
        )
    response = await client.post(
        f"/technicians/{market.tech.id}/suspend",
        json={"reason": "Review required"},
        headers=headers(market.admin.id, "admin_super"),
    )
    assert response.status_code == 200, response.text
    async with factory() as db:
        assert not (await db.get(m.TechnicianProfile, market.tech.id)).is_online
        assert (
            await db.scalar(
                select(m.JobDispatchOffer.response).where(
                    m.JobDispatchOffer.job_id == market.job.id
                )
            )
            == "withdrawn"
        )
        row = (
            await db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.entity_id == market.tech.id,
                    m.AuditLog.action == "technician:transition",
                )
            )
        ).one()
        assert row.after == {"status": "suspended", "reason": "Review required"}


async def test_review_updates_rating_atomically(factory,client):
    async with factory.begin() as db:
        market=await marketplace(db)
        market.job.status,market.job.assigned_technician_id="completed",market.tech.id
    response=await client.post(f"/jobs/{market.job.id}/review",json={"rating":4},headers=headers(market.customer.id,"customer"))
    assert response.status_code==201,response.text
    async with factory() as db:
        profile=await db.get(m.TechnicianProfile,market.tech.id)
        assert profile.rating_count==1
        assert profile.rating_avg==4
