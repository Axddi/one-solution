from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.domain import Conflict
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
    if entry_type == "payout" and await technician_balance(db, technician_id) < amount_paise:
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
