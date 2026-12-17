from uuid import UUID

import pytest
from conftest import make_user, marketplace
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from test_access import headers

from app import models as m
from app.dispatch import find_eligible_technicians
from app.ledger import post_transfer, technician_balance
from app.policy import Actor


async def test_settlement_debt_dispatch_and_idempotency(factory, client):
    async with factory.begin() as db:
        case = await marketplace(db)
        dispatcher = await make_user(db, "admin_dispatcher")
        support = await make_user(db, "admin_support")
        actor = Actor(case.admin.id, "admin_super")
        case.job.status = "awaiting_assignment"
        for index in range(2):
            await post_transfer(
                db,
                actor,
                technician_id=case.tech.id,
                technician_direction="debit",
                amount_paise=310000,
                entry_type="commission",
                reference=f"{case.job.id}-{index}",
            )
        assert case.tech.id not in {p.id for p, _ in await find_eligible_technicians(db, case.job)}
        assert (
            await db.scalar(
                select(func.count())
                .select_from(m.OutboxEvent)
                .where(
                    m.OutboxEvent.topic == "technician.debt_warning",
                    m.OutboxEvent.payload["technician_id"].astext == str(case.tech.id),
                )
            )
            == 1
        )
    admin = headers(case.admin.id, "admin_super")
    dispatch = headers(dispatcher.id, "admin_dispatcher")
    base = f"/technicians/{case.tech.id}"
    assert (await client.get(base + "/balance", headers=dispatch)).json() == {
        "debt_blocked": True,
        "percent_used": 206,
    }
    listing = (await client.get("/technicians?debt_blocked=true", headers=dispatch)).json()
    assert any(p["id"] == str(case.tech.id) for p in listing)
    assert all("balance_paise" not in p for p in listing)
    move = f"/jobs/{case.job.id}/transition"
    assignment = {"status": "assigned", "technician_id": str(case.tech.id)}
    assert (await client.post(move, headers=dispatch, json=assignment)).status_code == 409
    assert (await client.post(move, headers=admin, json=assignment)).status_code == 409
    assert (
        await client.post(move, headers=admin, json={**assignment, "note": "Manager approved"})
    ).status_code == 200
    admin["Idempotency-Key"] = str(case.job.id)
    payload = {
        "amount_paise": 620000,
        "method": "upi",
        "reference": "manual-reference",
        "note": "Received",
    }
    url = base + "/settlements"
    assert (
        await client.post(
            url,
            headers={**headers(support.id, "admin_support"), "Idempotency-Key": "x"},
            json=payload,
        )
    ).status_code == 403
    assert (
        await client.post(url, headers=admin, json={**payload, "amount_paise": 620001})
    ).status_code == 409
    first = await client.post(url, headers=admin, json=payload)
    assert first.status_code == 200
    assert (await client.post(url, headers=admin, json=payload)).json() == first.json()
    async with factory.begin() as db:
        assert await technician_balance(db, case.tech.id) == 0
        rows = (
            await db.scalars(
                select(m.LedgerEntry).where(
                    m.LedgerEntry.reference == f"settlement:{first.json()['id']}"
                )
            )
        ).all()
        assert sorted((e.direction, e.amount_paise) for e in rows) == [
            ("credit", 620000),
            ("debit", 620000),
        ]
        assert await db.scalar(
            select(m.AuditLog.id).where(
                m.AuditLog.action == "job:override_debt", m.AuditLog.entity_id == case.job.id
            )
        )
        assert await db.scalar(
            select(m.AuditLog.id).where(
                m.AuditLog.action == "settlement:record",
                m.AuditLog.entity_id == UUID(first.json()["id"]),
            )
        )
    with pytest.raises(IntegrityError, match="append-only"):
        async with factory.begin() as db:
            await db.execute(
                text("DELETE FROM cash_settlements WHERE id=:id"), {"id": UUID(first.json()["id"])}
            )
