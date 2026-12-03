"""Keep what each deployment of workers declares, so ingestors and pipelines stay offered while their workers
are scaled to zero, and turn the pipelines offered before 4.3.0 into a deployment an administrator removes."""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "f5008beed6e8"
down_revision = "b6d1f4a9c3e2"
branch_labels = None
depends_on = None

# Holds the pipelines registered before deployments existed, including those 4.2 offered, until removed.
BEFORE = "before-4.3.0"


def upgrade():
    op.add_column("workers", sa.Column("deployment", sa.String(), nullable=True))
    op.add_column("workers", sa.Column("scales_to_zero", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index("ix_workers_deployment", "workers", ["deployment"])
    deployments = op.create_table(
        "worker_deployments",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("capabilities", JSONB(), nullable=False),
        sa.Column("buckets", JSONB(), nullable=False),
        sa.Column("scales_to_zero", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("worker_version", sa.String(), nullable=True),
        sa.Column("package_version", sa.String(), nullable=True),
        sa.Column("registered_by", sa.String(), nullable=False),
        sa.Column("declared_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    rows = op.get_bind().execute(sa.text("SELECT name, description, schema_hash, last_seen_at FROM pipelines ORDER BY name")).all()
    if rows:
        capabilities = [{"name": name, "description": description, "file_extensions": [], "parameters_schema_hash": digest} for name, description, digest, _ in rows]
        seen = max(row[3] for row in rows)
        op.bulk_insert(deployments, [{"name": BEFORE, "kind": "postprocessing", "capabilities": capabilities, "buckets": [], "scales_to_zero": False,
                                      "registered_by": "migration", "declared_at": datetime.now(timezone.utc), "last_seen_at": seen}])


def downgrade():
    op.drop_table("worker_deployments")
    op.drop_index("ix_workers_deployment", table_name="workers")
    op.drop_column("workers", "scales_to_zero")
    op.drop_column("workers", "deployment")
