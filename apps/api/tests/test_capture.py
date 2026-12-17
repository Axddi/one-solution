import hashlib
import hmac
import json

from conftest import marketplace
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_access import headers

from app import models as m
from app.db import config


async def test_webhook_signature_and_replay(
    factory: async_sessionmaker[AsyncSession], client: AsyncClient, monkeypatch
):
    async with factory.begin() as db:
        case = await marketplace(db, payment_method="online")
        case.job.status = "work_done"
        case.job.final_amount_paise = 100000
    monkeypatch.setattr(config(), "webhook_secret", SecretStr("fixture-key"))
    auth = headers(case.customer.id, "customer")
    auth["Idempotency-Key"] = str(case.job.id)
    order = await client.post(f"/jobs/{case.job.id}/payments", headers=auth)
    assert order.status_code == 200
    assert (await client.post(f"/jobs/{case.job.id}/payments", headers=auth)).json() == order.json()
    raw = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": str(case.job.id),
                        "order_id": order.json()["order_id"],
                        "amount": 100000,
                        "currency": "INR",
                    }
                }
            },
        }
    ).encode()
    signed = {"X-Razorpay-Event-Id": str(case.job.id), "X-Razorpay-Signature": "invalid"}
    assert (await client.post("/webhooks/razorpay", content=raw, headers=signed)).status_code == 400
    async with factory.begin() as db:
        assert not await db.scalar(
            select(m.PaymentWebhookEvent.id).where(
                m.PaymentWebhookEvent.event_id == str(case.job.id)
            )
        )
    signed["X-Razorpay-Signature"] = hmac.new(b"fixture-key", raw, hashlib.sha256).hexdigest()
    for _ in range(2):
        assert (
            await client.post("/webhooks/razorpay", content=raw, headers=signed)
        ).status_code == 200
    async with factory.begin() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(m.PaymentWebhookEvent)
                .where(m.PaymentWebhookEvent.event_id == str(case.job.id))
            )
            == 1
        )
        assert (
            await db.scalar(select(m.Payment.status).where(m.Payment.job_id == case.job.id))
            == "captured"
        )


async def test_locked_amount_reopen_and_credit(factory, client):
    async with factory.begin() as db:
        case = await marketplace(db)
        case.job.status = "in_progress"
        case.job.assigned_technician_id = case.tech.id
    admin = headers(case.admin.id, "admin_super")
    tech = headers(case.tech.user_id, "technician")
    path = f"/jobs/{case.job.id}"
    move = path + "/transition"
    assert (await client.post(move, headers=tech, json={"status": "work_done"})).status_code == 200
    assert (
        await client.post(move, headers=admin, json={"status": "in_progress"})
    ).status_code == 409
    assert (
        await client.post(move, headers=tech, json={"status": "in_progress", "note": "fix quote"})
    ).status_code == 403
    assert (
        await client.post(move, headers=admin, json={"status": "in_progress", "note": "fix quote"})
    ).status_code == 200
    setting = "/settings/visit_fee_credited_against_final_bill"
    try:
        assert (await client.patch(setting, headers=admin, json={"value": True})).status_code == 200
        done = await client.post(move, headers=tech, json={"status": "work_done"})
        assert done.json()["final_amount_paise"] == 80000
    finally:
        assert (
            await client.patch(setting, headers=admin, json={"value": False})
        ).status_code == 200
    assert (
        await client.post(path + "/cash-collection", headers=tech, json={"amount_paise": 100000})
    ).status_code == 409
    assert (
        await client.post(path + "/cash-collection", headers=tech, json={"amount_paise": 80000})
    ).status_code == 200
    assert (
        await client.post(
            move, headers=admin, json={"status": "in_progress", "note": "correct price"}
        )
    ).status_code == 409
    assert (await client.post(move, headers=tech, json={"status": "completed"})).status_code == 200
