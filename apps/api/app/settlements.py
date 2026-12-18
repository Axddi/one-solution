from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header
from pydantic import BaseModel, Field
from sqlalchemy import column, func, select, table

from app import models as m
from app.auth import ActiveActor, Db
from app.domain import Conflict, audit, setting
from app.ledger import post_transfer, technician_balance
from app.policy import hidden, require, require_technician_row

router = APIRouter()


class Settlement(BaseModel):
    amount_paise: int = Field(strict=True, gt=0, le=10**12)
    method: Literal["cash", "upi"]
    reference: str = Field(min_length=1, max_length=128)
    note: str = Field(min_length=1, max_length=1000)


@router.post("/technicians/{profile_id}/settlements")
async def settle(
    profile_id: UUID,
    body: Settlement,
    db: Db,
    actor: ActiveActor,
    key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
):
    require(actor, "settlement:record")
    if not await db.get(m.TechnicianProfile, profile_id, with_for_update=True):
        raise hidden()
    old = await db.scalar(select(m.CashSettlement).where(m.CashSettlement.idempotency_key == key))
    if old:
        if old.technician_id != profile_id or any(
            getattr(old, k) != v for k, v in body.model_dump().items()
        ):
            raise Conflict("Idempotency key already used")
        return {"id": old.id}
    row = m.CashSettlement(
        technician_id=profile_id,
        recorded_by=actor.user_id,
        idempotency_key=key,
        **body.model_dump(),
    )
    db.add(row)
    await db.flush()
    await post_transfer(
        db,
        actor,
        technician_id=profile_id,
        technician_direction="credit",
        amount_paise=body.amount_paise,
        entry_type="cash_settlement",
        reference=f"settlement:{row.id}",
    )
    audit(
        db,
        actor,
        "settlement:record",
        row,
        after={"technician_id": str(profile_id), **body.model_dump()},
    )
    return {"id": row.id}


@router.get("/technicians/{profile_id}/balance")
async def balance(profile_id: UUID, db: Db, actor: ActiveActor):
    await require_technician_row(db, actor, "technician:view_balance", profile_id)
    if not await db.get(m.TechnicianProfile, profile_id):
        raise hidden()
    current = await technician_balance(db, profile_id)
    debt = max(-current, 0)
    limit = await setting(db, "technician_cash_debt_limit_paise")
    data = {"debt_blocked": debt > limit, "percent_used": debt * 100 // limit}
    if actor.role != "admin_dispatcher":
        data.update(balance_paise=current, debt_paise=debt, limit_paise=limit)
    return data


@router.get("/technicians")
async def list_technicians(db: Db, actor: ActiveActor, debt_blocked: bool | None = None,status: str|None=None,online: bool|None=None,rating: float|None=None,skill: UUID|None=None):
    require(actor, "technician:list")
    balances = table("technician_balance", column("technician_id"), column("balance_paise"))
    amount = func.coalesce(balances.c.balance_paise, 0)
    limit = await setting(db, "technician_cash_debt_limit_paise")
    query = select(m.TechnicianProfile, amount).outerjoin(
        balances, balances.c.technician_id == m.TechnicianProfile.id
    )
    if status:
        query=query.where(m.TechnicianProfile.status==status)
    if online is not None:
        query=query.where(m.TechnicianProfile.is_online==online)
    if rating is not None:
        query=query.where(m.TechnicianProfile.rating_avg>=rating)
    if skill:
        query=query.where(m.TechnicianProfile.id.in_(select(m.TechnicianSkill.technician_id).where(m.TechnicianSkill.category_id==skill,m.TechnicianSkill.verified)))
    if debt_blocked is not None:
        query = query.where(amount < -limit if debt_blocked else amount >= -limit)
    return [
        {
            "id": profile.id,
            "name": profile.display_name,
            "rating":profile.rating_avg,
            "status": profile.status,
            "is_online": profile.is_online,
            "debt_blocked": value < -limit,
            **({"balance_paise": int(value)} if actor.role == "admin_super" else {}),
        }
        for profile, value in await db.execute(query.order_by(m.TechnicianProfile.id))
    ]
