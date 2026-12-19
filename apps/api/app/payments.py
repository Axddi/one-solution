from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app import models as m
from app.auth import ActiveActor, Db
from app.db import config
from app.domain import Conflict, audit, now
from app.integrations import FakePaymentProvider, RazorpayPaymentProvider
from app.jobs import lock_job
from app.policy import hidden, require, technician_id
from app.seed import DEFAULTS

router = APIRouter()


class Collection(BaseModel):
    amount_paise: int = Field(strict=True, gt=0)


@router.post("/jobs/{job_id}/cash-collection")
async def collect(job_id: UUID, body: Collection, db: Db, actor: ActiveActor):
    require(actor, "payment:record_cash")
    job = await lock_job(db, job_id)
    if not job.assigned_technician_id or job.assigned_technician_id != await technician_id(
        db, actor
    ):
        raise hidden()
    if (
        job.status != "work_done"
        or job.payment_method != "cash"
        or job.final_amount_paise != body.amount_paise
    ):
        raise Conflict("Collection must match locked cash bill")
    row = await db.scalar(
        select(m.Payment).where(m.Payment.job_id == job_id, m.Payment.status == "captured")
    )
    if row is None:
        row = m.Payment(
            job_id=job_id,
            method="cash",
            provider="cash",
            amount_paise=body.amount_paise,
            status="captured",
            idempotency_key=f"cash:{job_id}",
            collected_by_technician_id=job.assigned_technician_id,
        )
        db.add(row)
        await db.flush()
        audit(db, actor, "cash_collected", row)
    return {"payment_id": row.id}


@router.post("/jobs/{job_id}/payments")
async def order(
    job_id: UUID,
    db: Db,
    actor: ActiveActor,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
):
    require(actor, "payment:create_online")
    job = await lock_job(db, job_id)
    if (actor.role == "customer" and actor.user_id != job.customer_id) or (
        actor.role != "customer" and job.source != "phone"
    ):
        raise hidden()
    if job.status != "work_done" or job.payment_method != "online" or job.final_amount_paise <= 0:
        raise Conflict("Online order requires a locked online bill")
    row = await db.scalar(
        select(m.Payment).where(
            m.Payment.job_id == job_id, m.Payment.status.in_(("pending", "captured"))
        )
    )
    if row is None:
        if config().app_env not in {"development", "test", "review"}:
            raise HTTPException(503, "Live orders unavailable")
        order_id = await FakePaymentProvider("").create_order(job, job.final_amount_paise)
        row = m.Payment(
            job_id=job_id,
            method="online",
            provider="razorpay",
            status="pending",
            amount_paise=job.final_amount_paise,
            provider_order_id=order_id,
            idempotency_key=f"order:{key}",
        )
        db.add(row)
        await db.flush()
    elif row.idempotency_key != f"order:{key}":
        raise Conflict("Order already exists")
    return {"order_id": row.provider_order_id, "payment_id": row.id}


@router.post("/webhooks/razorpay")
async def webhook(request: Request, db: Db):
    raw = await request.body()
    provider = RazorpayPaymentProvider(config().webhook_secret.get_secret_value())
    if not provider.verify_webhook_signature(raw, request.headers.get("X-Razorpay-Signature", "")):
        raise HTTPException(400, "Invalid signature")
    try:
        data = await request.json()
        event_id = request.headers["X-Razorpay-Event-Id"]
        payment = data["payload"]["payment"]["entity"]
        order_id, capture_id = payment["order_id"], payment["id"]
        if (
            data["event"] != "payment.captured"
            or payment["currency"] != "INR"
            or type(payment["amount"]) is not int
            or not capture_id
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid capture event") from None
    added = await db.scalar(
        insert(m.PaymentWebhookEvent)
        .values(provider="razorpay", event_id=event_id, payload=data, processed_at=now())
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(m.PaymentWebhookEvent.id)
    )
    if added is None:
        return {"processed": True}
    row = await db.scalar(select(m.Payment).where(m.Payment.provider_order_id == order_id))
    if row is None:
        raise Conflict("Unknown order")
    job = await lock_job(db, row.job_id)
    await db.refresh(row)
    if (
        row.status == "captured"
        and row.provider_payment_id == capture_id
        and row.amount_paise == payment["amount"]
    ):
        return {"processed": True}
    if (
        job.status != "work_done"
        or row.status != "pending"
        or row.amount_paise != payment["amount"]
        or row.amount_paise != job.final_amount_paise
    ):
        raise Conflict("Capture does not match locked order")
    row.status, row.provider_payment_id = "captured", capture_id
    return {"processed": True}


class SettingValue(BaseModel):
    value: Any


@router.patch("/settings/{key}")
async def edit_setting(key: str, body: SettingValue, db: Db, actor: ActiveActor):
    require(actor, "settings:edit")
    default = DEFAULTS.get(key)
    optional_integer = key in {"max_commission_paise", "new_technician_commission_bps"}
    if (type(default) not in (bool, int) and not optional_integer) or (
        type(body.value) is not type(default) and not (optional_integer and (body.value is None or type(body.value) is int))
    ):
        raise HTTPException(422, "Unsupported setting or value type")
    if isinstance(body.value, int) and not 0 <= body.value <= 10**12:
        raise HTTPException(422, "Setting out of range")
    if (
        key == "technician_cash_debt_warn_percent"
        and isinstance(body.value, int)
        and not 1 <= body.value <= 100
    ):
        raise HTTPException(422, "Warning percent must be 1 through 100")
    if key in {"technician_cash_debt_limit_paise", "approval_code_ttl_seconds"} and not body.value:
        raise HTTPException(422, "Positive value required")
    if key == "global_commission_bps" and isinstance(body.value, int) and body.value > 10000:
        raise HTTPException(422, "Invalid commission")
    if key == "new_technician_commission_bps" and isinstance(body.value, int) and body.value > 5000:
        raise HTTPException(422, "Introductory commission must be at most 5000 bps")
    if key in {"min_commission_paise", "max_commission_paise"}:
        rows = (await db.scalars(select(m.Setting).where(m.Setting.key.in_((
            "min_commission_paise", "max_commission_paise"
        ))).order_by(m.Setting.key).with_for_update())).all()
        values = {record.key: record.value for record in rows}
        other_key = "max_commission_paise" if key == "min_commission_paise" else "min_commission_paise"
        other = cast(int | None, values[other_key])
        minimum = cast(int, body.value) if key == "min_commission_paise" else cast(int, other)
        maximum = cast(int | None, body.value) if key == "max_commission_paise" else other
        if maximum is not None and maximum < minimum:
            raise HTTPException(422, "Maximum commission must be at least minimum")
        row = next(record for record in rows if record.key == key)
    else:
        row = (await db.scalars(select(m.Setting).where(m.Setting.key == key).with_for_update())).one()
    audit(db, actor, "settings:edit", row, {"value": row.value}, {"value": body.value})
    row.value = body.value
    return {"key": key, "value": row.value}
