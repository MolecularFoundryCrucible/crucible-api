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


def _unreadable(connection):
    counts = {}
    for table, columns in COLUMNS.items():
        for column in columns:
            count = connection.execute(sa.text(f"SELECT count(*) FROM {table} WHERE {column} IS NOT NULL AND NOT pg_input_is_valid({column}, 'timestamptz')")).scalar()
            if count:
                counts[f"{table}.{column}"] = count
    return counts


def upgrade():
    connection = op.get_bind()
    # Values without a zone were written by an older API in UTC.
    op.execute(sa.text("SET LOCAL TIME ZONE 'UTC'"))
    for table, columns in COLUMNS.items():
        for column in columns:
            op.execute(sa.text(f"UPDATE {table} SET {column} = NULL WHERE trim({column}) = ''"))
    if connection.execute(sa.text("SELECT current_setting('server_version_num')::int >= 160000")).scalar():
        unreadable = _unreadable(connection)
        if unreadable:
            raise RuntimeError(f"Timestamps PostgreSQL cannot read, by column: {unreadable}. Correct or clear them, then run the migration again.")
    # One ALTER per table, so each table is rewritten once.
    for table, columns in COLUMNS.items():
        changes = ", ".join(f"ALTER COLUMN {column} TYPE TIMESTAMPTZ USING {column}::timestamptz" for column in columns)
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
