from datetime import date, timedelta
from uuid import UUID, uuid4

import jwt
import pytest
from conftest import make_tech, make_user, marketplace
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import models as m
from app.auth import secret
from app.domain import now
from app.ledger import technician_balance

pytestmark = pytest.mark.integration


def headers(user_id: UUID, role: str) -> dict[str, str]:
    at = now()
    # Deliberately advertise an admin JWT role to prove DB reauthorization.
    token = jwt.encode({
        "sub": str(user_id), "roles": ["admin_super"], "iat": at,
        "exp": at + timedelta(minutes=15), "jti": str(uuid4()),
        "iss": "one-solution", "aud": "one-solution-api",
    }, secret(), algorithm="HS256")
    return {"Authorization": f"Bearer {token}", "X-Active-Role": role}


async def test_ownership_and_staff_permissions(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        other = await make_user(db, "customer")
        dispatcher = await make_user(db, "admin_dispatcher")
        support = await make_user(db, "admin_support")
        pending = await make_tech(db, case.job.category_id, role_status="pending")
        other_tech = await make_tech(db, case.job.category_id)
        db.add(m.TechnicianDocument(
            technician_id=case.tech.id, type="aadhaar", storage_key="private/test",
            id_last_four="1234",
        ))
        payment = m.Payment(
            job_id=case.job.id, amount_paise=1000, method="cash", provider="cash",
            idempotency_key=f"rbac:{case.job.id}",
        )
        db.add(payment)
        await db.flush()
    job_url = f"/jobs/{case.job.id}"
    cases = [
        (job_url, case.customer.id, "customer", 200),
        (job_url, other.id, "customer", 404),
        (job_url, case.customer.id, "admin_super", 403),
        (job_url, pending.user_id, "technician", 403),
        (job_url, case.tech.user_id, "technician", 404),
        (job_url, dispatcher.id, "admin_dispatcher", 200),
        (f"/addresses/{case.job.address_id}", other.id, "customer", 404),
        (f"/payments/{payment.id}", other.id, "customer", 404),
        (f"/payments/{payment.id}", dispatcher.id, "admin_dispatcher", 403),
        (f"/payments/{payment.id}", support.id, "admin_support", 200),
        (f"/technicians/{case.tech.id}/earnings", dispatcher.id, "admin_dispatcher", 403),
        (f"/technicians/{case.tech.id}/earnings", other_tech.user_id, "technician", 404),
        (f"/technicians/{case.tech.id}/earnings", case.tech.user_id, "technician", 200),
        (f"/technicians/{case.tech.id}/documents", case.customer.id, "customer", 403),
        (f"/technicians/{case.tech.id}/documents", other_tech.user_id, "technician", 404),
        ("/audit-logs", dispatcher.id, "admin_dispatcher", 403),
    ]
    for path, user, role, status in cases:
        response = await client.get(path, headers=headers(user, role))
        assert response.status_code == status, response.text
        if path == job_url and role == "admin_dispatcher":
            assert "quoted_amount_paise" not in response.json()
            assert "payment_status" not in response.json()
    doc = await client.get(f"/technicians/{case.tech.id}/documents",
                           headers=headers(case.tech.user_id, "technician"))
    assert doc.json()[0]["id_last_four"] == "1234"
    assert "storage_key" not in doc.json()[0]
    assert (await client.post(f"/services/{case.job.service_id}/prices",
        headers=headers(dispatcher.id, "admin_dispatcher"),
        json={"price_paise": 10000, "visit_fee_paise": 0})).status_code == 403
    assert (await client.patch(f"/payouts/{uuid4()}", headers=headers(support.id, "admin_support"),
                              json={"status": "approved"})).status_code == 403


async def test_role_changes_and_audit(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        dispatcher = await make_user(db, "admin_dispatcher")
        own = m.TechnicianProfile(user_id=case.admin.id, display_name="Admin", status="pending_approval")
        db.add(own)
        await db.flush()
    admin = headers(case.admin.id, "admin_super")
    customer_roles = f"/users/{case.customer.id}/roles"
    for role in ("admin_dispatcher", "admin_support", "admin_super"):
        response = await client.patch(f"/users/{case.admin.id}/roles", headers=admin,
                                      json={"role": role})
        assert response.status_code == 403
    for revoke in (False, True):
        response = await client.patch(customer_roles, headers=headers(dispatcher.id, "admin_dispatcher"),
                                      json={"role": "technician", "revoke": revoke})
        assert response.status_code == 403
    response = await client.patch(customer_roles, headers=admin, json={"role": "technician"})
    assert response.json()["status"] == "pending"
    async with factory.begin() as db:
        profile = (await db.scalars(select(m.TechnicianProfile).where(
            m.TechnicianProfile.user_id == case.customer.id
        ))).one()
        profile_id = profile.id
    self_approval = await client.patch(f"/technicians/{own.id}/status", headers=admin,
                                      json={"status": "active"})
    assert self_approval.status_code == 403
    submitting = await client.patch(f"/technicians/{profile_id}/status",
                                    headers=headers(case.customer.id, "customer"),
                                    json={"status": "pending_approval"})
    assert submitting.status_code == 200
    approval = await client.patch(f"/technicians/{profile_id}/status", headers=admin,
                                  json={"status": "active"})
    assert approval.json()["status"] == "active"
    technician = headers(case.customer.id, "technician")
    assert (await client.get(f"/technicians/{profile_id}/earnings", headers=technician)).status_code == 200
    revoked = await client.patch(customer_roles, headers=admin, json={"role": "technician", "revoke": True})
    assert revoked.json()["status"] == "revoked"
    assert (await client.get(f"/technicians/{profile_id}/earnings", headers=technician)).status_code == 403
    log = (await client.get("/audit-logs", headers=admin)).json()
    assert {"user:grant_role", "technician:approve", "user:revoke_role"} <= {
        row["action"] for row in log if row["actor_user_id"] == str(case.admin.id)
    }


async def test_refund_and_payout_audit(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient,
) -> None:
    from app.jobs import transition_job
    from app.policy import Actor

    async with factory.begin() as db:
        case = await marketplace(db, payment_method="online")
        support = await make_user(db, "admin_support")
        case.job.status = "in_progress"
        case.job.assigned_technician_id = case.tech.id
        payment = m.Payment(
            job_id=case.job.id, amount_paise=100_000, method="online", provider="razorpay",
            status="captured", idempotency_key=f"audit:{case.job.id}",
        )
        db.add(payment)
        await db.flush()
        await transition_job(db, case.job, "work_done", Actor(case.admin.id, "admin_super"))
        await transition_job(db, case.job, "completed", Actor(case.admin.id, "admin_super"))
    admin = headers(case.admin.id, "admin_super")
    support_headers = headers(support.id, "admin_support")
    refunds = f"/payments/{payment.id}/refunds"
    for amount, reference, role_headers, expected in [
        (50_001, "too-much", support_headers, 403),
        (50_000, "first", support_headers, 201),
        (50_000, "first", support_headers, 201),
        (1, "second", support_headers, 403),
        (10_000, "second", admin, 201),
    ]:
        response = await client.post(refunds, headers=role_headers,
                                     json={"amount_paise": amount, "reference": reference})
        assert response.status_code == expected, response.text
    payout = await client.post("/payouts", headers=admin, json={
        "technician_id": str(case.tech.id), "amount_paise": 30_000, "method": "upi",
        "period_start": str(date(2026, 1, 1)), "period_end": str(date(2026, 1, 31)),
    })
    assert payout.status_code == 201
    payout_url = f"/payouts/{payout.json()['id']}"
    assert (await client.patch(payout_url, headers=admin, json={"status": "paid", "reference": "x"})
            ).status_code == 409
    assert (await client.patch(payout_url, headers=admin, json={"status": "approved"})).status_code == 200
    assert (await client.patch(payout_url, headers=admin,
                              json={"status": "paid", "reference": f"upi-{case.job.id}"})).status_code == 200
    async with factory.begin() as db:
        assert await technician_balance(db, case.tech.id) == 2000
    log = (await client.get("/audit-logs", headers=admin)).json()
    assert {"refund:record", "payout:request", "payout:approved", "payout:paid"} <= {
        row["action"] for row in log if row["actor_user_id"] in {str(case.admin.id), str(support.id)}
    }


async def test_phone_booking_and_catalog_price_audit(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        dispatcher = await make_user(db, "admin_dispatcher")
    admin = headers(case.admin.id, "admin_super")
    dispatched = headers(dispatcher.id, "admin_dispatcher")
    response = await client.post("/jobs", headers=dispatched, json={
        "address_id": str(case.job.address_id), "customer_id": str(case.customer.id),
        "service_id": str(case.job.service_id), "source": "phone", "payment_method": "cash",
    })
    assert response.status_code == 201, response.text
    assert "quoted_amount_paise" not in response.json()
    created = response.json()["id"]
    async with factory.begin() as db:
        job = await db.get(m.Job, UUID(created))
        assert job and job.created_by_user_id == dispatcher.id
        category = m.ServiceCategory(name_en=f"Price {job.id}", name_hi="कीमत")
        db.add(category)
        await db.flush()
        service = m.Service(category_id=category.id, name_en="Test", name_hi="सेवा")
        db.add(service)
        await db.flush()
    response = await client.post(f"/services/{service.id}/prices", headers=admin,
                                 json={"price_paise": 12_000, "visit_fee_paise": 2_000})
    assert response.status_code == 201
    response2 = await client.post(f"/services/{service.id}/prices", headers=admin,
                                  json={"price_paise": 13_000, "visit_fee_paise": 2_000})
    assert response2.status_code == 201
    async with factory.begin() as db:
        historical = await db.get(m.ServicePrice, UUID(response.json()["id"]))
        assert historical and historical.effective_to and historical.price_paise == 12_000
        assert await db.scalar(select(m.AuditLog.id).where(
            m.AuditLog.entity_id == UUID(response2.json()["id"]), m.AuditLog.action == "price:edit",
        ))



async def test_service_area_and_customer_approval(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.status = "in_progress"
        case.job.started_at = now()
        case.job.assigned_technician_id = case.tech.id
        out_of_area = m.Address(
            user_id=case.customer.id, label="Outside", line1="Test", city="Delhi",
            pincode="110001", location="SRID=4326;POINT(78 29)",
        )
        db.add(out_of_area)
        await db.flush()
    customer = headers(case.customer.id, "customer")
    technician = headers(case.tech.user_id, "technician")
    outside = await client.post("/jobs", headers=customer, json={
        "address_id": str(out_of_area.id), "service_id": str(case.job.service_id),
        "payment_method": "cash",
    })
    assert outside.status_code == 409
    path = f"/jobs/{case.job.id}"
    proposed = await client.post(f"{path}/items", headers=technician, json={
        "type": "extra_charge", "description": "Test", "qty": 2, "unit_price_paise": 500,
    })
    assert proposed.status_code == 201, proposed.text
    blocked = await client.post(f"{path}/transition", headers=technician, json={"status": "completed"})
    assert blocked.status_code == 409
    pending = await client.get(f"{path}/items", headers=customer)
    assert pending.json()[0]["status"] == "proposed"
    accepted = await client.patch(
        f"{path}/items/{proposed.json()['id']}", headers=customer, json={"approve": True}
    )
    assert accepted.status_code == 200, accepted.text
    assert (await client.post(f"{path}/transition", headers=technician, json={"status": "work_done"})).status_code == 200
    assert (await client.post(f"{path}/cash-collection", headers=technician, json={"amount_paise": 101000})).status_code == 200
    finished = await client.post(f"{path}/transition", headers=technician, json={"status": "completed"})
    assert finished.status_code == 200, finished.text
    final = await client.get(path, headers=customer)
    assert final.json()["extra_charges_total_paise"] == 1000
    assert final.json()["final_amount_paise"] == 101_000
