from alembic import op

revision = "0005_workers"
down_revision = "0004_cash_settlements"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE jobs ADD queued_at timestamptz, ADD stuck_alerted_at timestamptz, ADD work_done_alerted_at timestamptz, ADD manual_dispatch_at timestamptz")
    op.execute("UPDATE jobs SET queued_at=coalesce((SELECT max(created_at) FROM job_status_events WHERE job_id=jobs.id AND to_status='awaiting_assignment'),requested_at) WHERE status='awaiting_assignment'")
    op.execute("ALTER TABLE outbox_events ADD failed_at timestamptz")
    op.execute("ALTER TABLE job_status_events ALTER actor_user_id DROP NOT NULL")


def downgrade():
    op.execute("ALTER TABLE job_status_events ALTER actor_user_id SET NOT NULL")
    op.execute("ALTER TABLE outbox_events DROP failed_at")
    op.execute("ALTER TABLE jobs DROP queued_at, DROP stuck_alerted_at, DROP work_done_alerted_at, DROP manual_dispatch_at")
