from decimal import Decimal

from geoalchemy2.functions import ST_Distance, ST_GeogFromText
from sqlalchemy import column, exists, func, select, table, true
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.domain import setting

BUSY = ("assigned", "en_route", "arrived", "in_progress", "awaiting_customer_approval", "work_done")


async def find_eligible_technicians(
    db: AsyncSession, job: m.Job, *, include_debt_blocked: bool = False
) -> list[tuple[m.TechnicianProfile, Decimal]]:
    point = ST_GeogFromText(
        f"SRID=4326;POINT({job.address_snapshot['longitude']} {job.address_snapshot['latitude']})"
    )
    distance = ST_Distance(m.TechnicianProfile.current_location, point)
    active_role = exists().where(
        m.UserRole.user_id == m.TechnicianProfile.user_id, m.UserRole.status == "active",
        m.UserRole.role_id == m.Role.id, m.Role.name == "technician",
    )
    skilled = exists().where(
        m.TechnicianSkill.technician_id == m.TechnicianProfile.id,
        m.TechnicianSkill.category_id == job.category_id, m.TechnicianSkill.verified.is_(True),
    )
    busy = exists().where(
        m.Job.assigned_technician_id == m.TechnicianProfile.id,
        m.Job.status.in_(BUSY), m.Job.id != job.id,
    )
    released = exists().where(m.AuditLog.entity_id==job.id,m.AuditLog.action=="job:release",
                              m.AuditLog.actor_user_id==m.TechnicianProfile.user_id)
    balances = table("technician_balance", column("technician_id"), column("balance_paise"))
    balance = select(balances.c.balance_paise).where(balances.c.technician_id == m.TechnicianProfile.id).scalar_subquery()
    limit = await setting(db, "technician_cash_debt_limit_paise")
    result = await db.execute(select(m.TechnicianProfile, distance).join(
        m.User, m.User.id == m.TechnicianProfile.user_id
    ).where(
        m.TechnicianProfile.status == "active", m.TechnicianProfile.is_online.is_(True),
        m.TechnicianProfile.current_location.is_not(None), m.User.deleted_at.is_(None),
        (true() if include_debt_blocked else func.coalesce(balance, 0) >= -limit),
        m.User.status == "active", active_role, skilled, ~busy, ~released,
    ).order_by(distance, m.TechnicianProfile.id))
    return [(profile, Decimal(str(metres))) for profile, metres in result]
