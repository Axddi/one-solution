from datetime import timedelta

import pytest
from conftest import make_user, marketplace
from sqlalchemy import select
from test_access import headers

from app import models as m
from app.domain import now


@pytest.mark.parametrize("scenario", ["attempts", "cross_job", "expired", "replay", "unassigned"])
async def test_start_codes(factory, client, monkeypatch, scenario):
    async with factory.begin() as db:
        case = await marketplace(db)
        other = await marketplace(db)
        for row in (case, other):
            row.job.status = "arrived"
            row.job.assigned_technician_id = row.tech.id
    monkeypatch.setattr("app.approvals.secrets.randbelow", lambda n: 234567)
    auth = headers(case.tech.user_id, "technician")
    path = f"/jobs/{case.job.id}"
    request = await client.post(
        path + "/approval-codes", headers=auth, json={"purpose": "job_start"}
    )
    assert request.status_code == 200
    assert set(request.json()) == {"challenge_id"}
    code = {**request.json(), "code": "234567"}
    if scenario == "attempts":
        for _ in range(5):
            assert (
                await client.post(path + "/start", headers=auth, json={**code, "code": "000000"})
            ).status_code == 403
        async with factory.begin() as db:
            assert (
                await db.scalar(
                    select(m.ApprovalCode.attempts).where(m.ApprovalCode.job_id == case.job.id)
                )
                == 5
            )
    if scenario == "cross_job":
        path = f"/jobs/{other.job.id}"
        auth = headers(other.tech.user_id, "technician")
    if scenario == "expired":
        async with factory.begin() as db:
            challenge = (
                await db.scalars(select(m.ApprovalCode).where(m.ApprovalCode.job_id == case.job.id))
            ).one()
            challenge.expires_at = now() - timedelta(seconds=1)
    if scenario == "unassigned":
        auth = headers(other.tech.user_id, "technician")
        assert (
            await client.post(path + "/approval-codes", headers=auth, json={"purpose": "job_start"})
        ).status_code == 404
    if scenario == "replay":
        assert (await client.post(path + "/start", headers=auth, json=code)).status_code == 200
    result = await client.post(path + "/start", headers=auth, json=code)
    assert result.status_code == {"replay": 409, "unassigned": 404}.get(scenario, 403)


async def test_admin_item_override(factory, client):
    async with factory.begin() as db:
        case = await marketplace(db)
        support = await make_user(db, "admin_support")
        case.job.status = "awaiting_customer_approval"
        item = m.JobItem(
            job_id=case.job.id,
            type="extra_charge",
            qty=1,
            unit_price_paise=100,
            description="part",
            proposed_by=case.tech.user_id,
        )
        db.add(item)
        await db.flush()
    path = f"/jobs/{case.job.id}/items/{item.id}/admin-decision"
    body = {"decision": "approve", "note": "Customer confirmed by phone"}
    auth = headers(case.admin.id, "admin_super")
    assert (await client.post(path, headers=auth, json={"decision": "approve"})).status_code == 422
    assert (
        await client.post(path, headers=headers(support.id, "admin_support"), json=body)
    ).status_code == 403
    assert (await client.post(path, headers=auth, json=body)).status_code == 200
    async with factory.begin() as db:
        audit = (await db.scalars(select(m.AuditLog).where(m.AuditLog.entity_id == item.id))).one()
        assert audit.after["via"] == "admin_override" and audit.after["note"] == body["note"]


async def test_item_code_and_cash_collection_ownership(factory, client, monkeypatch):
    async with factory.begin() as db:
        case = await marketplace(db)
        other = await marketplace(db)
        case.job.status = "awaiting_customer_approval"
        case.job.assigned_technician_id = case.tech.id
        item = m.JobItem(
            job_id=case.job.id,
            type="extra_charge",
            qty=1,
            unit_price_paise=100,
            description="part",
            proposed_by=case.tech.user_id,
        )
        db.add(item)
        await db.flush()
    monkeypatch.setattr("app.approvals.secrets.randbelow", lambda n: 123456)
    tech = headers(case.tech.user_id, "technician")
    wrong = headers(other.tech.user_id, "technician")
    path = f"/jobs/{case.job.id}"
    issue = await client.post(
        path + "/approval-codes",
        headers=tech,
        json={"purpose": "item_approval", "item_id": str(item.id)},
    )
    assert issue.status_code == 200
    body = {**issue.json(), "code": "123456"}
    approve = f"{path}/items/{item.id}/approve-with-code"
    assert (await client.post(approve, headers=wrong, json=body)).status_code == 404
    assert (await client.post(approve, headers=tech, json=body)).status_code == 200
    assert (
        await client.post(path + "/transition", headers=tech, json={"status": "work_done"})
    ).status_code == 200
    assert (
        await client.post(path + "/cash-collection", headers=wrong, json={"amount_paise": 100100})
    ).status_code == 404
    assert (
        await client.post(path + "/transition", headers=tech, json={"status": "completed"})
    ).status_code == 409
