from alembic import op

revision = "0008_commission_engine"
down_revision = "0007_operational_indexes"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE jobs ADD booking_fee_paise bigint NOT NULL DEFAULT 0, ADD commission_rule_applied text")
    op.execute("ALTER TABLE jobs ADD CONSTRAINT ck_jobs_booking_fee_paise CHECK (booking_fee_paise >= 0)")
    op.execute("ALTER TABLE jobs ADD CONSTRAINT ck_jobs_commission_rule_applied CHECK (commission_rule_applied IS NULL OR commission_rule_applied IN ('technician_override', 'new_technician', 'category', 'global'))")
    op.execute("ALTER TABLE payment_refunds ADD booking_fee_paise bigint NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE payment_refunds ADD CONSTRAINT ck_payment_refunds_booking_fee_paise CHECK (booking_fee_paise >= 0 AND booking_fee_paise <= amount_paise)")


def downgrade():
    op.execute("ALTER TABLE payment_refunds DROP CONSTRAINT ck_payment_refunds_booking_fee_paise, DROP booking_fee_paise")
    op.execute("ALTER TABLE jobs DROP CONSTRAINT ck_jobs_commission_rule_applied, DROP CONSTRAINT ck_jobs_booking_fee_paise, DROP commission_rule_applied, DROP booking_fee_paise")
