import hashlib
import hmac
import json

import pytest
from conftest import make_user, marketplace
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from test_access import headers

from app import models as m
from app.db import config
from app.integrations import RazorpayPaymentProvider
from app.ledger import post_transfer, technician_balance
from app.policy import Actor


@pytest.fixture
async def settings(factory):
    previous: dict[str, int | bool] = {}

    async def change(key, value):
        async with factory.begin() as db:
            row = (await db.scalars(select(m.Setting).where(m.Setting.key == key))).one()
            previous.setdefault(key, row.value)
            row.value = value

    yield change
    for key, value in list(previous.items()):
        await change(key, value)


async def assigned(factory, status, method="cash"):
    async with factory.begin() as db:
        case = await marketplace(db, payment_method=method)
        case.job.assigned_technician_id = case.tech.id
        case.job.status = status
        case.job.visit_fee_paise = 19900
    return case


async def close(client, case, outcome):
    who = (
        (case.customer.id, "customer")
        if outcome == "cancelled"
        else (case.tech.user_id, "technician")
    )
    response = await client.post(
        f"/jobs/{case.job.id}/transition",
        headers=headers(*who),
        json={"status": outcome, "note": "Customer declined work"},
    )
    assert response.status_code == 200
    return response.json()["status"]


async def assert_free(factory, case, outcome):
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.status == outcome
        assert job.final_amount_paise == job.cancellation_fee_paise == 0
        for model in (m.Payment, m.LedgerEntry):
            assert not await db.scalar(select(model.id).where(model.job_id == job.id))


async def pay_and_assert(factory, client, case, method, outcome, amount, commission):
    path = f"/jobs/{case.job.id}"
    technician = headers(case.tech.user_id, "technician")
    if method == "cash":
        collected = await client.post(
            path + "/cash-collection", headers=technician, json={"amount_paise": amount}
        )
        assert collected.status_code == 200
    else:
        async with factory.begin() as db:
            db.add(
                m.Payment(
                    job_id=case.job.id,
                    method="online",
                    provider="razorpay",
                    amount_paise=amount,
                    status="captured",
                    idempotency_key=f"test:{case.job.id}",
                )
            )
    completed = await client.post(
        path + "/transition", headers=technician, json={"status": "completed"}
    )
    assert completed.status_code == 200
    async with factory.begin() as db:
        job = await db.get(m.Job, case.job.id)
        assert job.status == outcome
        assert job.final_amount_paise == amount
        assert job.commission_amount_paise == commission
        assert job.commission_bps_applied == 2000
        assert job.technician_earning_paise == amount - commission
        assert job.cancellation_fee_paise == (amount if outcome == "cancelled" else 0)
        if outcome == "closed_visit_only":
            assert job.closed_visit_only_at is not None
        else:
            assert job.cancelled_at is not None
        rows = (
            await db.execute(
                select(
                    m.WalletAccount.owner_type, m.LedgerEntry.direction, m.LedgerEntry.amount_paise
                )
                .join(m.WalletAccount, m.LedgerEntry.account_id == m.WalletAccount.id)
                .where(m.LedgerEntry.job_id == job.id)
            )
        ).all()
        expected = [("technician", "debit", commission), ("platform", "credit", commission)]
        if method == "online":
            expected = [
                ("technician", "credit", amount - commission),
                ("platform", "debit", amount - commission),
            ]
        assert sorted(rows) == sorted(expected)


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_free_declined_visit(factory, client, settings, method):
    await settings("declined_quote_charges_visit_fee", False)
    case = await assigned(factory, "arrived", method)
    assert await close(client, case, "closed_visit_only") == "closed_visit_only"
    await assert_free(factory, case, "closed_visit_only")


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_paid_declined_visit(factory, client, method):
    case = await assigned(factory, "arrived", method)
    assert await close(client, case, "closed_visit_only") == "work_done"
    await pay_and_assert(factory, client, case, method, "closed_visit_only", 19900, 3980)


@pytest.mark.parametrize("method", ["cash", "online"])
async def test_en_route_cancellation_fee(factory, client, settings, method):
    await settings("cancel_after_en_route_fee_paise", 5000)
    case = await assigned(factory, "en_route", method)
    assert await close(client, case, "cancelled") == "work_done"
    await pay_and_assert(factory, client, case, method, "cancelled", 5000, 1000)


@pytest.mark.parametrize("method", ["cash", "online"])
@pytest.mark.parametrize("charged", [True, False])
async def test_arrived_cancellation_fee(factory, client, settings, method, charged):
    await settings("cancel_after_arrived_charges_visit_fee", charged)
    case = await assigned(factory, "arrived", method)
    assert await close(client, case, "cancelled") == ("work_done" if charged else "cancelled")
    if charged:
        await pay_and_assert(factory, client, case, method, "cancelled", 19900, 3980)
    else:
        await assert_free(factory, case, "cancelled")


async def test_items_cannot_be_proposed_after_work_done(factory, client):
    case = await assigned(factory, "work_done")
    result = await client.post(
        f"/jobs/{case.job.id}/items",
        headers=headers(case.tech.user_id, "technician"),
        json={"type": "extra_charge", "qty": 1, "unit_price_paise": 100, "description": "Part"},
    )
    assert result.status_code == 409
    async with factory.begin() as db:
        assert not await db.scalar(select(m.JobItem.id).where(m.JobItem.job_id == case.job.id))


async def debit(factory, case, amount):
    async with factory.begin() as db:
        from uuid import uuid4

        await post_transfer(
            db,
            Actor(case.admin.id, "admin_super"),
            technician_id=case.tech.id,
            technician_direction="debit",
            amount_paise=amount,
            entry_type="commission",
            reference=f"test:{uuid4()}",
        )


async def settle(client, case, amount):
    result = await client.post(
        f"/technicians/{case.tech.id}/settlements",
        headers={**headers(case.admin.id, "admin_super"), "Idempotency-Key": str(case.job.id)},
        json={"amount_paise": amount, "method": "cash", "reference": "receipt", "note": "Received"},
    )
    assert result.status_code == 200
    return result.json()["id"]


async def test_settlement_update_refused(factory, client):
    from uuid import UUID

    case = await assigned(factory, "arrived")
    await debit(factory, case, 1000)
    identifier = await settle(client, case, 1000)
    with pytest.raises(IntegrityError, match="append-only"):
        async with factory.begin() as db:
            await db.execute(
                text("UPDATE cash_settlements SET note='edited' WHERE id=:id"),
                {"id": UUID(identifier)},
            )


async def test_debt_warning_on_each_crossing(factory, client):
    case = await assigned(factory, "arrived")

    async def count():
        async with factory.begin() as db:
            return await db.scalar(
                select(func.count())
                .select_from(m.OutboxEvent)
                .where(
                    m.OutboxEvent.topic == "technician.debt_warning",
                    m.OutboxEvent.payload["technician_id"].astext == str(case.tech.id),
                )
            )

    await debit(factory, case, 239999)
    assert await count() == 0
    await debit(factory, case, 1)
    assert await count() == 1
    await debit(factory, case, 100)
    assert await count() == 1
    await settle(client, case, 101)
    async with factory.begin() as db:
        assert await technician_balance(db, case.tech.id) == -239999
    assert await count() == 1
    await debit(factory, case, 1)
    assert await count() == 2


@pytest.mark.parametrize("amount,expected", [(299999, 200), (300000, 200), (300001, 409)])
async def test_debt_assignment_boundary(factory, client, amount, expected):
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.status = "awaiting_assignment"
        dispatcher = await make_user(db, "admin_dispatcher")
    await debit(factory, case, amount)
    path = f"/jobs/{case.job.id}/transition"
    body = {"status": "assigned", "technician_id": str(case.tech.id)}
    result = await client.post(path, headers=headers(dispatcher.id, "admin_dispatcher"), json=body)
    assert result.status_code == expected
    if expected == 409:
        note = "Temporary manager authorization"
        result = await client.post(
            path, headers=headers(case.admin.id, "admin_super"), json={**body, "note": note}
        )
        assert result.status_code == 200
        async with factory.begin() as db:
            event = (
                await db.scalars(
                    select(m.AuditLog).where(
                        m.AuditLog.entity_id == case.job.id,
                        m.AuditLog.action == "job:override_debt",
                    )
                )
            ).one()
            assert event.actor_user_id == case.admin.id
            assert event.after["note"] == note


async def test_webhook_replay_preserves_full_state(factory, client, monkeypatch):
    case = await assigned(factory, "in_progress", "online")
    path = f"/jobs/{case.job.id}"
    technician = headers(case.tech.user_id, "technician")
    assert (
        await client.post(path + "/transition", headers=technician, json={"status": "work_done"})
    ).status_code == 200
    monkeypatch.setattr(config(), "webhook_secret", SecretStr("test-key"))
    order = await client.post(
        path + "/payments",
        headers={**headers(case.customer.id, "customer"), "Idempotency-Key": str(case.job.id)},
    )
    assert order.status_code == 200
    raw = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": str(case.job.id),
                        "order_id": order.json()["order_id"],
                        "amount": 99900,
                        "currency": "INR",
                    }
                }
            },
        }
    ).encode()
    auth = {
        "X-Razorpay-Event-Id": str(case.job.id),
        "X-Razorpay-Signature": hmac.new(b"test-key", raw, hashlib.sha256).hexdigest(),
    }

    async def snapshot():
        async with factory.begin() as db:
            payment = (
                await db.scalars(select(m.Payment).where(m.Payment.job_id == case.job.id))
            ).one()
            job = await db.get(m.Job, case.job.id)
            return (
                {c.name: getattr(payment, c.name) for c in m.Payment.__table__.columns},
                await db.scalar(
                    select(func.count())
                    .select_from(m.LedgerEntry)
                    .where(m.LedgerEntry.job_id == case.job.id)
                ),
                {c.name: getattr(job, c.name) for c in m.Job.__table__.columns},
            )

    assert (await client.post("/webhooks/razorpay", content=raw, headers=auth)).status_code == 200
    assert (
        await client.post(path + "/transition", headers=technician, json={"status": "completed"})
    ).status_code == 200
    before = await snapshot()
    assert (
        before[0]["status"] == "captured" and before[1] == 2 and before[2]["status"] == "completed"
    )
    assert (await client.post("/webhooks/razorpay", content=raw, headers=auth)).status_code == 200
    assert await snapshot() == before


@pytest.mark.parametrize(
    "case", ["valid", "altered_payload", "altered_signature", "wrong_secret", "empty"]
)
def test_razorpay_hmac_verification(case):
    payload = b"The quick brown fox jumps over the lazy dog"
    signature = "f7bc83f430538424b13298e6aa6fb143ef4d59a14946175997479dbc2d1a3cd8"
    provider = RazorpayPaymentProvider("other" if case == "wrong_secret" else "key")
    if case == "altered_payload":
        payload += b"!"
    if case == "altered_signature":
        signature = "0" + signature[1:]
    if case == "empty":
        signature = ""
    assert provider.verify_webhook_signature(payload, signature) is (case == "valid")


async def test_settings_edit_audit(factory, client, settings):
    key = "cancel_after_en_route_fee_paise"
    await settings(key, 200)
    case = await assigned(factory, "arrived")
    result = await client.patch(
        f"/settings/{key}", headers=headers(case.admin.id, "admin_super"), json={"value": 300}
    )
    assert result.status_code == 200
    async with factory.begin() as db:
        row = (await db.scalars(select(m.Setting).where(m.Setting.key == key))).one()
        event = (
            await db.scalars(
                select(m.AuditLog).where(
                    m.AuditLog.entity_id == row.id,
                    m.AuditLog.actor_user_id == case.admin.id,
                    m.AuditLog.action == "settings:edit",
                )
            )
        ).one()
        assert row.value == 300
        assert (event.before, event.after) == ({"value": 200}, {"value": 300})


async def test_settings_unknown_key(factory, client):
    case = await assigned(factory, "arrived")
    result = await client.patch(
        "/settings/not_a_setting",
        headers=headers(case.admin.id, "admin_super"),
        json={"value": 100},
    )
    assert result.status_code == 422


@pytest.mark.parametrize("invalid", ["100", True])
async def test_settings_invalid_value_type(factory, client, invalid):
    case = await assigned(factory, "arrived")
    result = await client.patch(
        "/settings/cancel_after_en_route_fee_paise",
        headers=headers(case.admin.id, "admin_super"),
        json={"value": invalid},
    )
    assert result.status_code == 422


@pytest.mark.parametrize("role", ["admin_dispatcher", "admin_support"])
async def test_settings_edit_forbidden_for_staff(factory, client, role):
    async with factory.begin() as db:
        user = await make_user(db, role)
    result = await client.patch(
        "/settings/cancel_after_en_route_fee_paise",
        headers=headers(user.id, role),
        json={"value": 100},
    )
    assert result.status_code == 403
