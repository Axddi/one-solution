import os
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app import db
from app import models as m
from app.auth import redis_client
from app.db import config, sessions
from app.jobs import create_job
from app.main import app
from app.policy import Actor


def phone() -> str:
    return f"+919{secrets.randbelow(10**9):09d}"


async def make_user(db: AsyncSession, role: str, status: str = "active") -> m.User:
    user = m.User(phone=phone(), name=role)
    db.add(user)
    await db.flush()
    role_id = (await db.scalars(select(m.Role.id).where(m.Role.name == role))).one()
    db.add(m.UserRole(user_id=user.id, role_id=role_id, status=status))
    await db.flush()
    return user


async def make_tech(
    db: AsyncSession, category_id: UUID, *, longitude: float = 77.16,
    online: bool = True, verified: bool = True, profile_status: str = "active",
    role_status: str = "active", override: int | None = None,
) -> m.TechnicianProfile:
    user = await make_user(db, "technician", status=role_status)
    tech = m.TechnicianProfile(
        user_id=user.id, display_name="Test technician", status=profile_status,
        is_online=online, current_location=f"SRID=4326;POINT({longitude} 28.62)",
        commission_bps_override=override,
    )
    db.add(tech)
    await db.flush()
    db.add(m.TechnicianSkill(technician_id=tech.id, category_id=category_id, verified=verified))
    await db.flush()
    return tech


@dataclass
class Marketplace:
    customer: m.User
    admin: m.User
    tech: m.TechnicianProfile
    job: m.Job


async def marketplace(
    db: AsyncSession, *, payment_method: str = "cash", override: int | None = None,
) -> Marketplace:
    customer = await make_user(db, "customer")
    admin = await make_user(db, "admin_super")
    category = (await db.scalars(select(m.ServiceCategory).where(
        m.ServiceCategory.name_en == "AC repair & service"
    ))).one()
    service = (await db.scalars(select(m.Service).where(
        m.Service.category_id == category.id, m.Service.name_en == "Not cooling"
    ))).one()
    address = m.Address(
        user_id=customer.id, label="Home", line1="Test address", city="Delhi", pincode="110001",
        location="SRID=4326;POINT(77.15 28.62)",
    )
    db.add(address)
    await db.flush()
    tech = await make_tech(db, category.id, override=override)
    job = await create_job(
        db, Actor(customer.id, "customer"), customer_id=customer.id,
        address_id=address.id, service_id=service.id, source="app", payment_method=payment_method,
        problem_notes=None, scheduled_for=None,
    )
    return Marketplace(customer, admin, tech, job)


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    url = make_url(config().database_url)
    if os.environ.get("ONE_SOLUTION_TEST_DB") != url.database or not (
        url.database and url.database.startswith("one_solution_test_")
    ):
        pytest.fail("Run integration tests through python -m app.test_runner")
    engine = create_async_engine(url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


@pytest.fixture
async def client(
    factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    old_config = config()
    monkeypatch.setattr(old_config, "app_env", "test")
    monkeypatch.setattr(old_config, "demo_otp_phones", "")
    monkeypatch.setattr(old_config, "demo_otp_code", type(old_config.demo_otp_code)(""))
    monkeypatch.setattr(db, "sessions", lambda: factory)
    address = f"10.{secrets.randbelow(256)}.{secrets.randbelow(256)}.{secrets.randbelow(254) + 1}"
    transport = ASGITransport(app=app, client=(address, 29999))
    async with AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http
    await redis_client().aclose()
    redis_client.cache_clear()
    sessions.cache_clear()
