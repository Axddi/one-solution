from alembic import op

revision = "0002_payment_step"
down_revision = "0001_marketplace"
branch_labels = None
depends_on = None


def constraints(extended: bool) -> None:
    statuses = "'requested','awaiting_assignment','offered','assigned','en_route','arrived','in_progress','awaiting_customer_approval','completed','cancelled'"
    busy = "'assigned','en_route','arrived','in_progress','awaiting_customer_approval'"
    if extended:
        statuses += ",'work_done','closed_visit_only'"
        busy += ",'work_done'"
    for table, col in (
        ("jobs", "status"),
        ("job_status_events", "from_status"),
        ("job_status_events", "to_status"),
    ):
        name = f"ck_{table}_{col}"
        op.drop_constraint(name, table)
        op.create_check_constraint(name, table, f"{col} IN ({statuses})")
    op.drop_index("jobs_busy_technician", table_name="jobs")
    op.execute(
        f"CREATE UNIQUE INDEX jobs_busy_technician ON jobs(assigned_technician_id) WHERE status IN ({busy})"
    )


def upgrade() -> None:
    op.execute(
        "ALTER TABLE jobs ADD work_done_at timestamptz, ADD closed_visit_only_at timestamptz, ADD pending_outcome text, ADD cancellation_fee_paise bigint NOT NULL DEFAULT 0"
    )
    constraints(True)


def downgrade() -> None:
    constraints(False)
    op.execute(
        "ALTER TABLE jobs DROP work_done_at, DROP closed_visit_only_at, DROP pending_outcome, DROP cancellation_fee_paise"
    )
