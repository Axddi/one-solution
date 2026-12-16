import hmac
import secrets
from collections.abc import Awaitable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from ipaddress import ip_address
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import models as m
from app.db import config, get_db
from app.domain import audit
from app.integrations import ConsoleOtpProvider, FixedDemoOtpProvider, OtpProvider
from app.permissions import CUSTOMER
from app.policy import Actor, require
from app.seed import PHONE_PATTERN

router = APIRouter()
Db = Annotated[AsyncSession, Depends(get_db, scope="function")]
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))]
ActiveHeader = Annotated[str | None, Header(alias="X-Active-Role")]
MAX_ATTEMPTS = 5
OTP_TTL = timedelta(minutes=5)
RATE_WINDOW = 600
RATE_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


class OtpRequest(BaseModel):
    phone: str = Field(pattern=PHONE_PATTERN)
    device_id: UUID
    platform: Literal["android", "ios", "other"] = "other"
    app_version: str | None = Field(default=None, max_length=40)


class OtpVerify(OtpRequest):
    challenge_id: UUID
    code: str = Field(pattern=r"^[0-9]{6}$")


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=43, max_length=128)
    device_id: UUID


class Tokens(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = 900


def now() -> datetime:
    return datetime.now(UTC)


def secret() -> str:
    value = config().auth_secret.get_secret_value()
    if len(value.encode()) < 32:
        raise HTTPException(503, "Authentication is not configured")
    return value


def digest(namespace: str, value: str) -> str:
    return hmac.digest(secret().encode(), f"{namespace}:{value}".encode(), "sha256").hex()


def request_ip(request: Request) -> str:
    try:
        return str(ip_address(request.client.host)) if request.client else "0.0.0.0"
    except ValueError:
        return "0.0.0.0"


@lru_cache
def redis_client() -> Redis:
    return Redis.from_url(config().redis_url)


async def rate_limit(phone: str, ip: str) -> None:
    for label, value, maximum in (("phone", phone, 5), ("ip", ip, 20)):
        count = await cast(Awaitable[int], redis_client().eval(
            RATE_SCRIPT, 1, f"one-solution:otp:{label}:{digest('rate', value)}", RATE_WINDOW
        ))
        if count > maximum:
            raise HTTPException(429, "OTP request limit reached", headers={"Retry-After": "600"})


def demo_numbers() -> frozenset[str]:
    cfg = config()
    if cfg.app_env not in {"development", "test", "review"}:
        return frozenset()
    return frozenset(x.strip() for x in cfg.demo_otp_phones.split(",") if x.strip())


def otp_provider(phone: str) -> tuple[OtpProvider, str]:
    cfg = config()
    if cfg.app_env not in {"development", "test", "review"}:
        raise HTTPException(503, "OTP delivery is not configured")
    allowed = demo_numbers()
    if phone in allowed:
        code = cfg.demo_otp_code.get_secret_value()
        if len(code) != 6 or not code.isascii() or not code.isdigit():
            raise HTTPException(503, "Demo OTP is not configured")
        if phone == cfg.super_admin_phone:
            raise HTTPException(403, "This number cannot use demo OTP")
        return FixedDemoOtpProvider(allowed, code), code
    if cfg.app_env == "review":
        raise HTTPException(503, "OTP delivery is not configured")
    return ConsoleOtpProvider(), f"{secrets.randbelow(1_000_000):06d}"


async def role_statuses(db: AsyncSession, user_id: UUID) -> dict[str, str]:
    rows = await db.execute(select(m.Role.name, m.UserRole.status).join(
        m.UserRole, m.UserRole.role_id == m.Role.id
    ).where(m.UserRole.user_id == user_id))
    return {row.name: row.status for row in rows}


def active_user(user: m.User | None) -> m.User:
    if user is None or user.deleted_at is not None or user.status != "active":
        raise HTTPException(401, "Invalid authentication")
    return user


async def get_current_user(credentials: Bearer, db: Db) -> m.User:
    if credentials is None:
        raise HTTPException(401, "Bearer access token required", headers={"WWW-Authenticate": "Bearer"})
    try:
        claims = jwt.decode(
            credentials.credentials, secret(), algorithms=["HS256"],
            issuer="one-solution", audience="one-solution-api",
            options={"require": ["sub", "iat", "exp", "jti", "roles", "iss", "aud"]},
        )
        user_id = UUID(claims["sub"])
    except (jwt.InvalidTokenError, ValueError, TypeError):
        raise HTTPException(401, "Invalid access token") from None
    user = active_user(await db.get(m.User, user_id))
    if claims.get("demo") is True:
        await check_demo_login(db, user)
    return user


CurrentUser = Annotated[m.User, Depends(get_current_user)]


async def active_role(
    request: Request, user: CurrentUser, db: Db, role: ActiveHeader = None,
) -> Actor:
    if (role is None or (await role_statuses(db, user.id)).get(role) != "active"
            or (user.phone in demo_numbers() and role != CUSTOMER)):
        raise HTTPException(403, "An active role is required")
    return Actor(user.id, role, request_ip(request))


ActiveActor = Annotated[Actor, Depends(active_role)]


def require_roles(*roles: str):
    def check(actor: ActiveActor) -> Actor:
        if actor.role not in roles:
            raise HTTPException(403, "Role denied")
        return actor
    return check


def require_permission(permission: str):
    def check(actor: ActiveActor) -> Actor:
        require(actor, permission)
        return actor
    return check


async def check_demo_login(db: AsyncSession, user: m.User) -> None:
    if user.phone not in demo_numbers() or any(
        name != CUSTOMER and status == "active"
        for name, status in (await role_statuses(db, user.id)).items()
    ):
        raise HTTPException(403, "Demo authentication is limited to demo customer accounts")


async def issue_tokens(
    db: AsyncSession, user: m.User, device: m.Device, *, is_demo: bool
) -> tuple[Tokens, UUID]:
    if is_demo:
        await check_demo_login(db, user)
    at = now()
    refresh = secrets.token_urlsafe(48)
    refresh_id = uuid4()
    db.add(m.RefreshToken(
        id=refresh_id, user_id=user.id, device_id=device.id, is_demo=is_demo,
        token_hash=digest("refresh", refresh), expires_at=at + timedelta(days=30),
    ))
    roles = await role_statuses(db, user.id)
    access = jwt.encode({
        "sub": str(user.id), "roles": sorted(r for r, status in roles.items() if status == "active"),
        "iat": at, "exp": at + timedelta(minutes=15), "jti": str(uuid4()),
        "iss": "one-solution", "aud": "one-solution-api", "demo": is_demo,
    }, secret(), algorithm="HS256")
    return Tokens(access_token=access, refresh_token=refresh), refresh_id


@router.post("/auth/otp/request", status_code=202)
async def request_otp(body: OtpRequest, request: Request, db: Db) -> dict[str, UUID]:
    ip = request_ip(request)
    await rate_limit(body.phone, ip)
    provider, code = otp_provider(body.phone)
    challenge_id = uuid4()
    db.add(m.OtpChallenge(
        id=challenge_id, phone=body.phone, device_id=body.device_id, purpose="login",
        is_demo=isinstance(provider, FixedDemoOtpProvider),
        code_hash=digest("otp", f"{challenge_id}:{code}"), expires_at=now() + OTP_TTL, ip=ip,
    ))
    await db.flush()
    await provider.send_otp(body.phone, code)
    return {"challenge_id": challenge_id}


@router.post("/auth/otp/verify", response_model=Tokens)
async def verify_otp(body: OtpVerify, db: Db) -> Tokens | JSONResponse:
    if config().app_env not in {"development", "test", "review"}:
        raise HTTPException(503, "OTP delivery is not configured")
    challenge = await db.scalar(select(m.OtpChallenge).where(
        m.OtpChallenge.id == body.challenge_id,
        m.OtpChallenge.phone == body.phone,
        m.OtpChallenge.device_id == body.device_id,
        m.OtpChallenge.purpose == "login",
    ).with_for_update())
    if (challenge is None or challenge.consumed_at is not None or
            challenge.expires_at <= now() or challenge.attempts >= MAX_ATTEMPTS):
        raise HTTPException(401, "Invalid or expired challenge")
    challenge.attempts += 1
    if not hmac.compare_digest(challenge.code_hash, digest("otp", f"{challenge.id}:{body.code}")):
        # The transaction must commit the failed attempt before sending this response.
        return JSONResponse({"detail": "Invalid or expired challenge"}, status_code=401)
    challenge.consumed_at = now()
    user_id = (await db.execute(insert(m.User).values(phone=body.phone)
        .on_conflict_do_nothing(index_elements=[m.User.phone]).returning(m.User.id)
    )).scalar_one_or_none()
    user = active_user(await db.scalar(select(m.User).where(
        m.User.phone == body.phone
    ).with_for_update()))
    if user_id is not None:
        customer = (await db.scalars(select(m.Role.id).where(m.Role.name == "customer"))).one()
        membership = m.UserRole(user_id=user.id, role_id=customer, status="active")
        db.add_all([membership, m.CustomerProfile(user_id=user.id)])
        await db.flush()
        audit(db, Actor(user.id, CUSTOMER, str(challenge.ip)), "user:register_role", membership,
              after={"role": CUSTOMER, "status": "active"})
    user.last_login_at = now()
    await db.execute(insert(m.Device).values(
        id=body.device_id, user_id=user.id, platform=body.platform,
        app_version=body.app_version, last_seen_at=now(),
    ).on_conflict_do_nothing(index_elements=[m.Device.id]))
    device = await db.get(m.Device, body.device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(401, "Invalid device")
    device.last_seen_at = now()
    device.platform = body.platform
    device.app_version = body.app_version
    await db.execute(update(m.RefreshToken).where(
        m.RefreshToken.device_id == device.id, m.RefreshToken.revoked_at.is_(None)
    ).values(revoked_at=now()))
    tokens, _ = await issue_tokens(db, user, device, is_demo=challenge.is_demo)
    return tokens


async def lock_refresh(db: AsyncSession, body: RefreshRequest) -> m.RefreshToken | None:
    token_hash = digest("refresh", body.refresh_token)
    token = await db.scalar(select(m.RefreshToken).where(
        m.RefreshToken.token_hash == token_hash, m.RefreshToken.device_id == body.device_id
    ))
    if token is None:
        return None
    # Login, refresh and logout acquire the user lock before locking or revoking tokens.
    await db.scalar(select(m.User.id).where(m.User.id == token.user_id).with_for_update())
    return await db.get(m.RefreshToken, token.id, populate_existing=True, with_for_update=True)


@router.post("/auth/refresh", response_model=Tokens)
async def refresh(body: RefreshRequest, db: Db) -> Tokens:
    old = await lock_refresh(db, body)
    if old is None or old.revoked_at is not None or old.expires_at <= now():
        raise HTTPException(401, "Invalid refresh token")
    user = active_user(await db.get(m.User, old.user_id))
    device = await db.get(m.Device, old.device_id)
    if device is None or device.user_id != user.id:
        raise HTTPException(401, "Invalid device")
    device.last_seen_at = now()
    tokens, replacement_id = await issue_tokens(db, user, device, is_demo=old.is_demo)
    await db.flush()
    old.revoked_at = now()
    old.replaced_by_id = replacement_id
    return tokens


@router.post("/auth/logout", status_code=204)
async def logout(body: RefreshRequest, db: Db) -> Response:
    token = await lock_refresh(db, body)
    if token is not None and token.revoked_at is None:
        token.revoked_at = now()
    return Response(status_code=204)


@router.get("/me")
async def me(user: CurrentUser, db: Db, role: ActiveHeader = None) -> dict[str, Any]:
    roles = await role_statuses(db, user.id)
    if role is not None and roles.get(role) != "active":
        raise HTTPException(403, "An active role is required")
    technician_status = await db.scalar(select(m.TechnicianProfile.status).where(
        m.TechnicianProfile.user_id == user.id
    ))
    return {
        "id": user.id, "phone": user.phone, "name": user.name, "email": user.email,
        "language": user.language, "status": user.status,
        "roles": [{"role": name, "status": roles[name]} for name in sorted(roles)],
        "active_role": role, "technician_status": technician_status,
    }
