from datetime import timedelta

import pytest
from conftest import marketplace
from sqlalchemy import select
from test_access import headers

from app import models as m
from app.domain import now


async def setup(factory, purpose):
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.assigned_technician_id = case.tech.id
        case.job.status = "arrived" if purpose == "job_start" else "awaiting_customer_approval"
        item = m.JobItem(
            job_id=case.job.id,
            type="extra_charge",
            qty=1,
            unit_price_paise=100,
            description="Part",
            proposed_by=case.tech.user_id,
        )
        db.add(item)
        await db.flush()
    return case, item


def route(case, item, purpose):
    root = f"/jobs/{case.job.id}"
    return root + ("/start" if purpose == "job_start" else f"/items/{item.id}/approve-with-code")


async def issue(client, case, item, purpose, auth=None):
    payload = {"purpose": purpose}
    if purpose == "item_approval":
        payload["item_id"] = str(item.id)
    return await client.post(
        f"/jobs/{case.job.id}/approval-codes",
        headers=auth or headers(case.tech.user_id, "technician"),
        json=payload,
    )


@pytest.fixture(params=["job_start", "item_approval"])
async def approval(request, factory, client, monkeypatch):
    purpose = request.param
    case, item = await setup(factory, purpose)
    with monkeypatch.context() as patch:
        patch.setattr("app.approvals.secrets.randbelow", lambda n: 234567)
        result = await issue(client, case, item, purpose)
    assert result.status_code == 200
    return case, item, purpose, {**result.json(), "code": "234567"}


async def test_code_attempt_limit(factory, client, approval):
    case, item, purpose, body = approval
    for attempt in range(1, 6):
        response = await client.post(
            route(case, item, purpose),
            headers=headers(case.tech.user_id, "technician"),
            json={**body, "code": "000000"},
        )
        assert response.status_code == 403
        async with factory.begin() as db:
            assert (
                await db.scalar(
                    select(m.ApprovalCode.attempts).where(m.ApprovalCode.job_id == case.job.id)
                )
                == attempt
            )
    assert (
        await client.post(
            route(case, item, purpose), headers=headers(case.tech.user_id, "technician"), json=body
        )
    ).status_code == 403


async def test_expired_approval_code(factory, client, approval, monkeypatch):
    case, item, purpose, body = approval
    future = now() + timedelta(days=1)
    monkeypatch.setattr("app.approvals.now", lambda: future)
    assert (
        await client.post(
            route(case, item, purpose), headers=headers(case.tech.user_id, "technician"), json=body
        )
    ).status_code == 403


async def test_cross_job_approval_code(factory, client, approval):
    _, _, purpose, body = approval
    other, item = await setup(factory, purpose)
    assert (
        await client.post(
            route(other, item, purpose),
            headers=headers(other.tech.user_id, "technician"),
            json=body,
        )
    ).status_code == 403


async def test_unassigned_technician_code(factory, client, approval):
    case, item, purpose, body = approval
    other, _ = await setup(factory, purpose)
    auth = headers(other.tech.user_id, "technician")
    assert (await issue(client, case, item, purpose, auth)).status_code == 404
    assert (
        await client.post(route(case, item, purpose), headers=auth, json=body)
    ).status_code == 404


async def test_consumed_code_refuses_replay_in_eligible_state(factory, client, approval):
    case, item, purpose, body = approval
    auth = headers(case.tech.user_id, "technician")
    url = route(case, item, purpose)
    assert (await client.post(url, headers=auth, json=body)).status_code == 200
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        job.status = case.job.status
        job.start_approved_via = None
        pending = await db.get(m.JobItem, item.id)
        pending.status = "proposed"
        pending.approved_by_customer_at = None
        pending.approved_via = None
    replay = await client.post(url, headers=auth, json=body)
    assert replay.status_code == 403
    assert replay.json()["detail"] == "Approval code already consumed"


@pytest.mark.parametrize(
    "source,target",
    [
        ("job_start", "item_approval"),
        ("item_approval", "job_start"),
        ("item_approval", "different_item"),
    ],
)
async def test_code_bound_to_purpose_and_item(factory, client, monkeypatch, source, target):
    case, item = await setup(factory, source)
    monkeypatch.setattr("app.approvals.secrets.randbelow", lambda n: 234567)
    issued = await issue(client, case, item, source)
    assert issued.status_code == 200
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        job.status = "arrived" if target == "job_start" else "awaiting_customer_approval"
        if target == "different_item":
            item = m.JobItem(
                job_id=case.job.id,
                type="extra_charge",
                qty=1,
                unit_price_paise=100,
                description="Other part",
                proposed_by=case.tech.user_id,
            )
            db.add(item)
            await db.flush()
    response = await client.post(
        route(case, item, target),
        headers=headers(case.tech.user_id, "technician"),
        json={**issued.json(), "code": "234567"},
    )
    assert response.status_code == 403


@pytest.mark.parametrize("purpose", ["job_start", "item_approval"])
async def test_approval_issuance_window(factory, client, monkeypatch, purpose):
    case, item = await setup(factory, purpose)
    other, other_item = await setup(factory, purpose)
    timestamp = now()
    monkeypatch.setattr("app.approvals.now", lambda: timestamp)
    for _ in range(3):
        assert (await issue(client, case, item, purpose)).status_code == 200
    assert (await issue(client, case, item, purpose)).status_code == 429
    assert (await issue(client, other, other_item, purpose)).status_code == 200
    alternate = "item_approval" if purpose == "job_start" else "job_start"
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        job.status = "arrived" if alternate == "job_start" else "awaiting_customer_approval"
    assert (await issue(client, case, item, alternate)).status_code == 200
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        job.status = case.job.status
    timestamp += timedelta(minutes=10, seconds=1)
    assert (await issue(client, case, item, purpose)).status_code == 200


@pytest.mark.parametrize("purpose", ["job_start", "item_approval"])
async def test_approval_sms_recipient_and_response(factory, client, monkeypatch, purpose):
    case, item = await setup(factory, purpose)
    messages = []

    class RecordingProvider:
        async def send_sms(self, phone, template, params):
            messages.append((phone, template, params["code"]))

    monkeypatch.setattr("app.approvals.ConsoleNotificationProvider", RecordingProvider)
    issued = await issue(client, case, item, purpose)
    assert issued.status_code == 200
    [(phone, template, code)] = messages
    assert (phone, template) == (case.customer.phone, purpose)
    assert set(issued.json()) == {"challenge_id"}
    accepted = await client.post(
        route(case, item, purpose),
        headers=headers(case.tech.user_id, "technician"),
        json={**issued.json(), "code": code},
    )
    assert accepted.status_code == 200
    assert code not in accepted.text
    async with factory.begin() as db:
        stored = await db.scalar(select(m.ApprovalCode).where(m.ApprovalCode.job_id == case.job.id))
        assert stored.code_hash != code


@pytest.mark.parametrize("via", ["customer_code", "customer_app", "admin_override"])
async def test_item_approval_provenance(factory, client, monkeypatch, via):
    case, item = await setup(factory, "item_approval")
    root = f"/jobs/{case.job.id}/items/{item.id}"
    if via == "customer_code":
        monkeypatch.setattr("app.approvals.secrets.randbelow", lambda n: 234567)
        issued = await issue(client, case, item, "item_approval")
        response = await client.post(
            root + "/approve-with-code",
            headers=headers(case.tech.user_id, "technician"),
            json={**issued.json(), "code": "234567"},
        )
    elif via == "customer_app":
        response = await client.patch(
            root, headers=headers(case.customer.id, "customer"), json={"approve": True}
        )
    else:
        response = await client.post(
            root + "/admin-decision",
            headers=headers(case.admin.id, "admin_super"),
            json={"decision": "approve", "note": "Confirmed by telephone"},
        )
    assert response.status_code == 200
    async with factory.begin() as db:
        stored = await db.get(m.JobItem, item.id)
        assert stored.approved_via == via


async def test_owner_app_start_approval(factory, client):
    case, item = await setup(factory, "job_start")
    result = await client.post(
        f"/jobs/{case.job.id}/approve-start", headers=headers(case.customer.id, "customer")
    )
    assert result.status_code == 200
    started = await client.post(
        route(case, item, "job_start"), headers=headers(case.tech.user_id, "technician")
    )
    assert started.json() == {"status": "in_progress"}


@pytest.mark.parametrize("note", ["too short", " " * 12])
async def test_override_requires_meaningful_note(factory, client, note):
    case, item = await setup(factory, "item_approval")
    result = await client.post(
        f"/jobs/{case.job.id}/items/{item.id}/admin-decision",
        headers=headers(case.admin.id, "admin_super"),
        json={"decision": "approve", "note": note},
    )
    assert result.status_code == 422
