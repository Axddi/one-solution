from alembic import op

revision = "0006_release_count"
down_revision = "0005_workers"
branch_labels = depends_on = None


def upgrade():
    op.execute("ALTER TABLE technician_profiles ADD release_count integer NOT NULL DEFAULT 0")


def downgrade():
    op.execute("ALTER TABLE technician_profiles DROP release_count")
