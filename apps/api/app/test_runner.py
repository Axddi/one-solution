"""Run migrations, seed and tests inside a freshly created local database."""

import asyncio
import os
import secrets
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import asyncpg
from sqlalchemy.engine import make_url

from app.db import config


async def database_command(url: str, statement: str) -> None:
    connection = await asyncpg.connect(url)
    try:
        await connection.execute(statement)
    finally:
        await connection.close()


def main() -> None:
    url = make_url(config().database_url)
    maintenance_url = url.set(drivername="postgresql", database="postgres")
    database = f"one_solution_test_{uuid4().hex}"
    dsn = maintenance_url.render_as_string(hide_password=False)
    env = {
        **os.environ,
        "DATABASE_URL": url.set(database=database).render_as_string(hide_password=False),
        "ONE_SOLUTION_TEST_DB": database,
        "APP_ENV": "test",
        "AUTH_SECRET": secrets.token_urlsafe(48),
        "SUPER_ADMIN_PHONE": "+919000000001",
        "DEMO_OTP_PHONES": "",
        "DEMO_OTP_CODE": "",
    }
    api_dir = Path(__file__).resolve().parent.parent
    asyncio.run(database_command(dsn, f'CREATE DATABASE "{database}"'))
    try:
        for command in [
            ("alembic", "upgrade", "head"),
            ("alembic", "check"),
            ("alembic", "downgrade", "base"),
            ("alembic", "upgrade", "head"),
            ("alembic", "check"),
            ("app.seed",),
            ("pytest", *sys.argv[1:]),
        ]:
            subprocess.run([sys.executable, "-m", *command], cwd=api_dir, env=env, check=True)
    finally:
        asyncio.run(database_command(dsn, f'DROP DATABASE "{database}" WITH (FORCE)'))


if __name__ == "__main__":
    main()
