from datetime import date

import pytest
from conftest import marketplace
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import models as m
from app.administration import (
    PAYOUT_TRANSITIONS,
    TECHNICIAN_TRANSITIONS,
    transition_payout,
    transition_technician,
)
from app.domain import Conflict
from app.ledger import post_transfer
from app.policy import Actor

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    ("start", "end"), [(start, end) for start, targets in TECHNICIAN_TRANSITIONS.items()
                        for end in sorted(targets)],
)
async def test_technician_transitions(
    factory: async_sessionmaker[AsyncSession], start: str, end: str,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        case.tech.status = start
        await db.flush()
        profile = await transition_technician(
            db, Actor(case.admin.id, "admin_super"), case.tech.id, end
        )
        assert profile.status == end
        status = (await db.scalars(select(m.UserRole.status).where(
            m.UserRole.user_id == case.tech.user_id
        ))).one()
        assert status == ("active" if end == "active" else "pending")


@pytest.mark.parametrize(
    ("start", "end"), [(start, end) for start, targets in PAYOUT_TRANSITIONS.items()
                        for end in sorted(targets)],
)
async def test_payout_transitions(
    factory: async_sessionmaker[AsyncSession], start: str, end: str,
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        actor = Actor(case.admin.id, "admin_super")
        payout = m.Payout(
            technician_id=case.tech.id, amount_paise=2000, method="bank", status=start,
            period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
        )
        db.add(payout)
        await db.flush()
        if end == "paid":
            await post_transfer(
                db, actor, technician_id=case.tech.id, technician_direction="credit",
                amount_paise=2000, entry_type="bonus", reference=f"bonus:{case.tech.id}",
            )
        await transition_payout(db, actor, payout.id, end, f"test:{payout.id}")
        assert payout.status == end
        if end == "paid":
            assert payout.paid_at


async def test_invalid_technician_and_payout_transitions(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    async with factory.begin() as db:
        case = await marketplace(db)
        actor = Actor(case.admin.id, "admin_super")
        with pytest.raises(Conflict):
            await transition_technician(db, actor, case.tech.id, "pending_approval")
        payout = m.Payout(
            technician_id=case.tech.id, amount_paise=2000, method="bank", status="approved",
            period_start=date(2026, 1, 1), period_end=date(2026, 1, 31),
        )
        db.add(payout)
        await db.flush()
        with pytest.raises(Conflict, match="Insufficient technician balance"):
            await transition_payout(db, actor, payout.id, "paid", f"test:{payout.id}")
        assert payout.status == "approved"
