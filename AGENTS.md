# One Solution conventions

- Python 3.12, FastAPI, async SQLAlchemy 2 with typed mappings, Alembic, PostgreSQL 16/PostGIS and Redis.
- Use UUID keys, UTC timestamptz, snake_case, explicit foreign-key deletion rules and documented soft deletes.
- Store money as BIGINT integer paise. Store commissions as integer basis points. Calculate balances from immutable, balanced ledger postings.
- Recheck the active role against persisted membership on each request. Apply permissions and ownership checks together, and use 404 for out-of-scope resource IDs.
- Audit sensitive writes. Audit logs, job status history and ledger rows are append-only. Write job completion and its ledger postings in one transaction.
- Store keyed OTP and refresh token hashes. Keep private document keys and at most four ID digits. Never commit secrets or enable demo OTPs in production.
- Preserve localized catalog names and immutable booking-time address and price snapshots.
- Run `python -m app.test_runner -q`, `python -m ruff check .` and `python -m mypy app` from `apps/api`. Update the RBAC matrix, migration and documentation with the corresponding code changes.
- Keep third-party delivery and payment work behind interfaces. Changes to app placeholders require an explicit UI task.

- Lock the bill at work_done, require matching collection before posting and bind approval codes to job, purpose and item. Serialize debt checks on the technician profile and record settlements as immutable balanced postings.

- Use the Asia/Kolkata calendar year for job numbers and UTC instants for event timestamps.
- Lock jobs before offer changes. Worker batches claim work with FOR UPDATE SKIP LOCKED. Outbox consumers deduplicate deliveries by event UUID.
- Fee waivers require super-admin authorization, an audit reason and zero ledger postings. Keep dispatcher responses free of monetary amounts.
