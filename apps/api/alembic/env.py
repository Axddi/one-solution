import asyncio

from alembic import context
from sqlalchemy import Connection, pool
from sqlalchemy.ext.asyncio import create_async_engine

from app.db import config
from app.models import Base


def include_name(name: str | None, type_: str, parent_names: dict[str, str]) -> bool:
    return type_ != "table" or name != "spatial_ref_sys"


def run(connection: Connection | None = None) -> None:
    context.configure(
        connection=connection, url=config().database_url, target_metadata=Base.metadata,
        include_name=include_name, literal_binds=connection is None, compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def online() -> None:
    engine = create_async_engine(config().database_url, poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run()
else:
    asyncio.run(online())
