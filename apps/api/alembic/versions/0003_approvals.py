from alembic import op

revision = "0003_approvals"
down_revision = "0002_payment_step"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD start_approved_via text")
    op.execute(
        "ALTER TABLE job_items ADD approved_via text, ADD decision_note text, ADD decided_by uuid REFERENCES users(id) ON DELETE RESTRICT"
    )
    op.execute(
        "UPDATE job_items SET approved_via='customer_app' WHERE approved_by_customer_at IS NOT NULL"
    )
    op.execute("""CREATE TABLE approval_codes (
        id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE RESTRICT,
        item_id uuid REFERENCES job_items(id) ON DELETE RESTRICT, purpose text NOT NULL,
        code_hash text NOT NULL, expires_at timestamptz NOT NULL, attempts integer NOT NULL DEFAULT 0,
        consumed_at timestamptz, delivered_to_phone text NOT NULL, created_by uuid NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
        CONSTRAINT ck_approval_target CHECK ((purpose='job_start' AND item_id IS NULL) OR (purpose='item_approval' AND item_id IS NOT NULL)),
        CONSTRAINT ck_approval_attempts CHECK (attempts BETWEEN 0 AND 5))""")
    op.execute("CREATE INDEX ix_approval_job_purpose ON approval_codes(job_id,purpose,created_at)")


def downgrade() -> None:
    op.drop_table("approval_codes")
    op.execute("ALTER TABLE job_items DROP approved_via, DROP decision_note, DROP decided_by")
    op.execute("ALTER TABLE jobs DROP start_approved_via")
