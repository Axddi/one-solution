from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import marketplace
from sqlalchemy import text

from app import jobs


async def test_job_number_uses_kolkata_new_year(factory, monkeypatch):
    at = datetime(2026, 12, 31, 19, tzinfo=UTC)
    monkeypatch.setattr(jobs, "now", lambda: at)
    async with factory.begin() as db:
        market = await marketplace(db)
        assert market.job.job_number.startswith("OS-2027-")
        assert market.job.requested_at == at


@pytest.mark.parametrize(
    ("query", "index"),
    [
        (
            "SELECT id FROM jobs WHERE status='work_done' ORDER BY created_at LIMIT 10",
            "ix_jobs_status_created_at",
        ),
        (
            "SELECT id FROM job_dispatch_offers WHERE response IS NULL ORDER BY expires_at LIMIT 10",
            "ix_offers_open_expires_at",
        ),
        (
            "SELECT id FROM technician_location_pings ORDER BY recorded_at LIMIT 10",
            "ix_pings_recorded_at",
        ),
        ("SELECT id FROM approval_codes WHERE job_id=:job_id", "ix_approval_job_purpose"),
    ],
)
async def test_operational_query_has_index_path(factory, query, index):
    async with factory.begin() as db:
        await db.execute(text("SET LOCAL enable_seqscan=off"))
        # This checks whether an ordered index path exists, independent of fixture size.
        await db.execute(text("SET LOCAL enable_sort=off"))
        plan = await db.scalars(text("EXPLAIN " + query), {"job_id": uuid4()})
        assert index in "\n".join(plan)
