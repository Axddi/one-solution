from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.domain import Conflict, setting
from app.policy import Actor


async def technician_balance(db: AsyncSession, technician_id: UUID) -> int:
    result = await db.scalar(text(
        "SELECT balance_paise FROM technician_balance WHERE technician_id = :technician_id"
    ), {"technician_id": technician_id})
    return int(result or 0)


async def post_transfer(
    db: AsyncSession, actor: Actor, *, technician_id: UUID, technician_direction: str,
    amount_paise: int, entry_type: str, reference: str, job_id: UUID | None = None,
    payment_id: UUID | None = None, payout_id: UUID | None = None,
) -> None:
    if amount_paise < 0 or technician_direction not in {"debit", "credit"}:
        raise ValueError("Invalid ledger transfer")
    if amount_paise == 0:
        return
    await db.get(m.TechnicianProfile, technician_id, with_for_update=True)
    await db.execute(insert(m.WalletAccount).values(
        owner_type="technician", owner_id=technician_id
    ).on_conflict_do_nothing(index_elements=[m.WalletAccount.owner_id]))
    tech_id = (await db.scalars(select(m.WalletAccount.id).where(
        m.WalletAccount.owner_id == technician_id
    ))).one()
    platform_id = (await db.scalars(select(m.WalletAccount.id).where(
        m.WalletAccount.owner_type == "platform"
    ))).one()
    lock_ids = sorted((tech_id, platform_id))
    await db.execute(select(m.WalletAccount.id).where(
        m.WalletAccount.id.in_(lock_ids)
    ).order_by(m.WalletAccount.id).with_for_update())
    balance = await technician_balance(db, technician_id)
    if entry_type == "cash_settlement" and amount_paise > -balance:
        raise Conflict("Settlement exceeds current debt")
    if entry_type == "payout" and balance < amount_paise:
        raise Conflict("Insufficient technician balance")
    transaction = m.LedgerTransaction(reference=reference)
    db.add(transaction)
    await db.flush()
    platform_direction = "credit" if technician_direction == "debit" else "debit"
    for account_id, direction in ((tech_id, technician_direction), (platform_id, platform_direction)):
        db.add(m.LedgerEntry(
            transaction_id=transaction.id, account_id=account_id, direction=direction,
            amount_paise=amount_paise, entry_type=entry_type, job_id=job_id, payment_id=payment_id,
            payout_id=payout_id, reference=reference, created_by=actor.user_id,
        ))
    await db.flush()
    limit = await setting(db,"technician_cash_debt_limit_paise")
    percent = await setting(db,"technician_cash_debt_warn_percent")
    after = balance + (amount_paise if technician_direction == "credit" else -amount_paise)
    if -balance * 100 < limit * percent <= -after * 100:
        db.add(m.OutboxEvent(topic="technician.debt_warning",payload={
            "technician_id":str(technician_id),"transaction_id":str(transaction.id),
        }))
