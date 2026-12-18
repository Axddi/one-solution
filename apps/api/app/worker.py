from arq import cron, run_worker  # type: ignore[import-not-found]
from arq.connections import RedisSettings  # type: ignore[import-not-found]

from app.background import (
    alert_stuck_jobs,
    cleanup_expired_codes,
    expire_offers,
    process_outbox,
    purge_location_pings,
)
from app.db import config


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(config().redis_url)
    functions = (
        expire_offers,
        alert_stuck_jobs,
        process_outbox,
        purge_location_pings,
        cleanup_expired_codes,
    )
    cron_jobs = (
        cron(expire_offers, second=set(range(0, 60, 10))),
        cron(process_outbox, second=set(range(0, 60, 5))),
        cron(alert_stuck_jobs, second=0),
        cron(purge_location_pings, hour=2, minute=0),
        cron(cleanup_expired_codes, hour=2, minute=5),
    )


if __name__ == "__main__":
    run_worker(WorkerSettings)
