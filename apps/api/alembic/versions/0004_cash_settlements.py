from alembic import op

revision = "0004_cash_settlements"
down_revision = "0003_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_job_items_item_customer_approval", "job_items")
    op.create_check_constraint(
        "ck_job_items_item_customer_approval",
        "job_items",
        "status <> 'approved' OR approved_by_customer_at IS NOT NULL OR (approved_via IS NOT DISTINCT FROM 'admin_override' AND decided_by IS NOT NULL AND length(trim(decision_note)) >= 10 AND decision_note IS NOT NULL)",
    )
    op.execute("""CREATE TABLE cash_settlements (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(),
        technician_id uuid NOT NULL REFERENCES technician_profiles(id) ON DELETE RESTRICT,
        amount_paise bigint NOT NULL CONSTRAINT ck_settlement_amount CHECK(amount_paise > 0),
        method text NOT NULL CONSTRAINT ck_settlement_method CHECK(method IN ('cash','upi')),
        reference text NOT NULL, note text NOT NULL, idempotency_key text NOT NULL UNIQUE,
        recorded_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT)""")
    op.execute("CREATE INDEX ix_cash_settlements_technician_id ON cash_settlements(technician_id)")
    op.execute(
        "CREATE TRIGGER cash_settlements_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON cash_settlements FOR EACH STATEMENT EXECUTE FUNCTION protect_append_only()"
    )


def downgrade() -> None:
    op.drop_constraint("ck_job_items_item_customer_approval", "job_items")
    op.create_check_constraint(
        "ck_job_items_item_customer_approval",
        "job_items",
        "status <> 'approved' OR approved_by_customer_at IS NOT NULL",
    )
    op.drop_table("cash_settlements")
