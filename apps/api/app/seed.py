import asyncio
import re
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.db import config, sessions
from app.permissions import ROLES

PHONE_PATTERN = r"^\+[1-9][0-9]{7,14}$"

CATALOG = (
    ("AC repair & service", "एसी मरम्मत और सर्विस", "Not cooling", "ठंडा नहीं कर रहा"),
    ("Plumbing", "प्लंबिंग", "Leaking tap", "नल से रिसाव"),
    ("Electrical", "बिजली का काम", "Switch repair", "स्विच की मरम्मत"),
    ("Gas stove & oven", "गैस चूल्हा और ओवन", "Burner repair", "बर्नर की मरम्मत"),
    ("Kitchen installation & maintenance", "रसोई स्थापना और रखरखाव",
     "Cabinet installation", "कैबिनेट स्थापना"),
    ("Chimney repair & service", "चिमनी मरम्मत और सर्विस", "Chimney cleaning", "चिमनी की सफाई"),
)
DEFAULTS = {
    "dispatch_accept_seconds": 40,
    "default_visit_fee_paise": 20_000,
    "global_commission_bps": 2_000,
    "min_commission_paise": 0,
    "max_commission_paise": None,
    "new_technician_commission_bps": None,
    "new_technician_window_days": 30,
    "new_technician_window_jobs": 0,
    "customer_booking_fee_paise": 0,
    "support_refund_limit_paise": 50_000,
    "cancellation_rules": {"before_start": True},
    "cancel_after_en_route_fee_paise": 0,
    "cancel_after_arrived_charges_visit_fee": True,
    "declined_quote_charges_visit_fee": True,
    "visit_fee_credited_against_final_bill": False,
    "approval_code_ttl_seconds": 900,
    "require_job_start_code": True,
    "technician_cash_debt_limit_paise": 300000,
    "technician_cash_debt_warn_percent": 80,
    "auto_dispatch_enabled": True,
    "max_dispatch_attempts": 5,
    "stuck_job_minutes": 10,
    "work_done_stuck_minutes": 60,
    "location_ping_retention_days": 60,
    "warranty_days": 7,
}
PRICE_START = datetime(2025, 1, 1, tzinfo=UTC)


async def add_once(db: AsyncSession, model: type[m.Base], **values: Any) -> None:
    await db.execute(insert(model).values(**values).on_conflict_do_nothing())


async def seed(db: AsyncSession, admin_phone: str) -> None:
    if not re.fullmatch(PHONE_PATTERN, admin_phone):
        raise ValueError("Set SUPER_ADMIN_PHONE to an E.164 number")
    await db.execute(text("SELECT pg_advisory_xact_lock(17485620)"))
    for role in ROLES:
        await add_once(db, m.Role, name=role)
    for key, value in DEFAULTS.items():
        await add_once(db, m.Setting, key=key, value=value)
    await add_once(
        db, m.AppConfig, key="public", min_supported_app_version="1.0.0",
        feature_flags={"coupons": False, "online_payment": False},
    )
    await add_once(db, m.WalletAccount, owner_type="platform")
    await add_once(
        db, m.ServiceArea, name="PLACEHOLDER – central Delhi (replace before launch)",
        boundary="SRID=4326;POLYGON((77.10 28.55,77.30 28.55,77.30 28.75,"
                 "77.10 28.75,77.10 28.55))",
    )
    for index, (en, hi, service_en, service_hi) in enumerate(CATALOG):
        await add_once(db, m.ServiceCategory, name_en=en, name_hi=hi, sort_order=index)
        category_id = (await db.scalars(
            select(m.ServiceCategory.id).where(m.ServiceCategory.name_en == en)
        )).one()
        await add_once(
            db, m.Service, category_id=category_id, name_en=service_en, name_hi=service_hi
        )
        service_id = (await db.scalars(select(m.Service.id).where(
            m.Service.category_id == category_id, m.Service.name_en == service_en
        ))).one()
        await add_once(
            db, m.ServicePrice, service_id=service_id, effective_from=PRICE_START,
            price_paise=80_000, visit_fee_paise=20_000,
        )
    await add_once(db, m.User, phone=admin_phone, name="Super admin")
    user_id = (await db.scalars(select(m.User.id).where(m.User.phone == admin_phone))).one()
    role_id = (await db.scalars(
        select(m.Role.id).where(m.Role.name == "admin_super")
    )).one()
    # Subsequent runs preserve explicit revocations and cannot bootstrap another super admin.
    if await db.scalar(select(m.UserRole.id).where(m.UserRole.role_id == role_id)) is None:
        await bootstrap_admin(db, user_id, role_id)


async def bootstrap_admin(db: AsyncSession, user_id: UUID, role_id: UUID) -> None:
    result = await db.execute(insert(m.UserRole).values(
        user_id=user_id, role_id=role_id, status="active"
    ).on_conflict_do_nothing().returning(m.UserRole.id))
    grant_id = result.scalar_one_or_none()
    if grant_id is not None:
        db.add(m.AuditLog(
            action="user:grant_role", entity_type="user_roles", entity_id=grant_id,
            after={"user_id": str(user_id), "role": "admin_super", "status": "active"},
        ))


async def main() -> None:
    async with sessions().begin() as db:
        await seed(db, config().super_admin_phone)


if __name__ == "__main__":
    asyncio.run(main())
