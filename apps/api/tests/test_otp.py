from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from conftest import phone
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import models as m
from app.db import config
from app.domain import now

pytestmark = pytest.mark.integration
CODE = "654321"


async def challenge(client: AsyncClient, phone_number: str | None = None) -> dict[str, str]:
    phone_number = phone_number or phone()
    config().demo_otp_phones = phone_number
    config().demo_otp_code = type(config().demo_otp_code)(CODE)
    data = {"phone": phone_number, "device_id": str(uuid4()), "platform": "android"}
    response = await client.post("/auth/otp/request", json=data)
    assert response.status_code == 202, response.text
    return {**data, "challenge_id": response.json()["challenge_id"], "code": CODE}


@pytest.mark.parametrize("failure", ["expiry", "attempts", "replay", "device"])
async def test_otp_guards(
    client: AsyncClient, factory: async_sessionmaker[AsyncSession], failure: str,
) -> None:
    data = await challenge(client)
    challenge_id = UUID(data["challenge_id"])
    async with factory.begin() as db:
        record = await db.get(m.OtpChallenge, challenge_id)
        assert record and record.code_hash != CODE and len(record.code_hash) == 64
        if failure == "expiry":
            record.expires_at = now() - timedelta(seconds=1)
    if failure == "attempts":
        for _ in range(5):
            assert (await client.post("/auth/otp/verify", json={**data, "code": "000000"})
                    ).status_code == 401
        async with factory.begin() as db:
            assert (await db.scalars(select(m.OtpChallenge.attempts).where(
                m.OtpChallenge.id == challenge_id
            ))).one() == 5
    if failure == "replay":
        assert (await client.post("/auth/otp/verify", json=data)).status_code == 200
    if failure == "device":
        data["device_id"] = str(uuid4())
    assert (await client.post("/auth/otp/verify", json=data)).status_code == 401


@pytest.mark.parametrize(("limit", "same_phone"), [(5, True), (20, False)])
async def test_rate_limit(client: AsyncClient, limit: int, same_phone: bool) -> None:
    number = phone()
    device = str(uuid4())
    for _ in range(limit):
        await challenge(client, number if same_phone else phone())
    response = await client.post("/auth/otp/request", json={
        "phone": number if same_phone else phone(), "device_id": device,
    })
    assert response.status_code == 429


async def test_first_login_and_refresh_rotation(client: AsyncClient) -> None:
    data = await challenge(client)
    response = await client.post("/auth/otp/verify", json=data)
    assert response.status_code == 200
    tokens = response.json()
    me = await client.get("/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert me.json()["roles"] == [{"role": "customer", "status": "active"}]
    assert me.json()["phone"] == data["phone"]
    payload = {"refresh_token": tokens["refresh_token"], "device_id": data["device_id"]}
    assert (await client.post("/auth/refresh", json={**payload, "device_id": str(uuid4())})
            ).status_code == 401
    rotated = await client.post("/auth/refresh", json=payload)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["refresh_token"] != tokens["refresh_token"]
    assert (await client.post("/auth/refresh", json=payload)).status_code == 401
    updated = {**payload, "refresh_token": rotated.json()["refresh_token"]}
    assert (await client.post("/auth/logout", json=updated)).status_code == 204
    assert (await client.post("/auth/refresh", json=updated)).status_code == 401


async def test_production_disables_demo_provider(client: AsyncClient) -> None:
    number = phone()
    config().app_env = "production"
    config().demo_otp_phones = number
    config().demo_otp_code = type(config().demo_otp_code)(CODE)
    response = await client.post("/auth/otp/request", json={"phone": number, "device_id": str(uuid4())})
    assert response.status_code == 503


async def test_public_config(client: AsyncClient) -> None:
    response = await client.get("/config")
    assert response.status_code == 200
    assert response.json()["min_supported_app_version"] == "1.0.0"
    assert response.json()["feature_flags"]["coupons"] is False
