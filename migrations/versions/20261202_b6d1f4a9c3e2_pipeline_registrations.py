"""Keep the pipelines postprocessing workers register, with their parameters schema, and record on each run the
schema it was checked against and its warnings."""
from datetime import datetime, timezone
import hashlib
import json

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "b6d1f4a9c3e2"
down_revision = "a8e4f2c61d37"
branch_labels = None
depends_on = None

NO_PARAMETERS = {"additionalProperties": False, "properties": {}, "title": "NoParameters", "type": "object"}
# The pipelines the API offered before workers registered them; offered until they register or for 30 days.
EXISTING = {
    "carrier_segmentation": "Postprocessing: segment a sample-carrier photo into one image per sample position.",
    "insitu_aggregation": "Postprocessing: aggregate in-situ spectra into a new linked dataset with a summary plot.",
    "rga_analysis": "Postprocessing: analyze residual gas analyzer (RGA) data.",
    "mosaic_stitch": "Postprocessing: stitch image tiles into a mosaic.",
}


def upgrade():
    pipelines = op.create_table(
        "pipelines",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("parameters_schema", JSONB(), nullable=False),
        sa.Column("schema_hash", sa.String(length=64), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    digest = hashlib.sha256(json.dumps(NO_PARAMETERS, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    op.bulk_insert(pipelines, [{"name": name, "description": description, "parameters_schema": NO_PARAMETERS, "schema_hash": digest, "last_seen_at": now} for name, description in EXISTING.items()])
    op.add_column("postprocessingrun", sa.Column("parameters_schema_hash", sa.String(length=64), nullable=True))
    op.add_column("postprocessingrun", sa.Column("warnings", JSONB(), nullable=False, server_default=sa.text("'[]'")))


def downgrade():
    op.drop_column("postprocessingrun", "warnings")
    op.drop_column("postprocessingrun", "parameters_schema_hash")
    op.drop_table("pipelines")
