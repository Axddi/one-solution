from alembic import op

revision = "0007_operational_indexes"
down_revision = "0006_release_count"
branch_labels = depends_on = None


def upgrade():
    op.execute("CREATE INDEX ix_jobs_status_created_at ON jobs (status, created_at)")
    op.execute("CREATE INDEX ix_offers_open_expires_at ON job_dispatch_offers (expires_at) WHERE response IS NULL")
    op.execute("CREATE INDEX ix_pings_recorded_at ON technician_location_pings (recorded_at)")


def downgrade():
    op.execute("DROP INDEX ix_pings_recorded_at")
    op.execute("DROP INDEX ix_offers_open_expires_at")
    op.execute("DROP INDEX ix_jobs_status_created_at")
