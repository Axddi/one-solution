from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / "infra" / ".env", extra="ignore"
    )
    database_url: str = "postgresql+asyncpg://one_solution:local_only@127.0.0.1:5432/one_solution"
    redis_url: str = "redis://127.0.0.1:6379/0"
    app_env: str = "development"
    webhook_secret: SecretStr = SecretStr("")
    auth_secret: SecretStr = SecretStr("")
    super_admin_phone: str = ""
    demo_otp_phones: str = ""
    demo_otp_code: SecretStr = SecretStr("")


@lru_cache
def config() -> Config:
    return Config()


@lru_cache
def sessions() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(create_async_engine(config().database_url), expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with sessions().begin() as db:
        yield db
