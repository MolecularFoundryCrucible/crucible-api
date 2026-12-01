"""Store the remaining text timestamps as TIMESTAMPTZ, so every timestamp the API returns is UTC, and keep the
warnings an ingestion request was created with."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "a8e4f2c61d37"
down_revision = "f7a3d9c2b815"
branch_labels = None
depends_on = None

COLUMNS = {
    "ingestionrequest": ("time_created", "time_completed"),
    "deletionrequest": ("request_time", "review_time"),
    "deletionauditlog": ("request_time", "review_time", "deleted_at"),
}
ZONE = "'(Z|[+-][0-9]{2}(:?[0-9]{2})?)$'"


def _as_timestamptz(column):
    # Values without a zone were written by an older API in UTC.
    return f"CASE WHEN {column} ~ {ZONE} THEN {column}::timestamptz ELSE {column}::timestamp AT TIME ZONE 'UTC' END"


def upgrade():
    # One ALTER per table, so each table is rewritten once.
    for table, columns in COLUMNS.items():
        changes = ", ".join(f"ALTER COLUMN {column} TYPE TIMESTAMPTZ USING {_as_timestamptz(column)}" for column in columns)
        op.execute(sa.text(f"ALTER TABLE {table} {changes}"))
    op.add_column("ingestionrequest", sa.Column("warnings", JSONB(), nullable=False, server_default=sa.text("'[]'")))


def downgrade():
    op.drop_column("ingestionrequest", "warnings")
    for table, columns in COLUMNS.items():
        changes = ", ".join(
            f"ALTER COLUMN {column} TYPE VARCHAR USING to_char({column} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"')"
            for column in columns
        )
        op.execute(sa.text(f"ALTER TABLE {table} {changes}"))
