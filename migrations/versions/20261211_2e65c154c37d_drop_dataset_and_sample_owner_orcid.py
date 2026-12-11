"""Drop dataset and sample owner_orcid; owner_user_id names the owner."""
import sqlalchemy as sa
from alembic import op

revision = "2e65c154c37d"
down_revision = "32a5c0c808df"
branch_labels = None
depends_on = None

TABLES = ("dataset", "sample")


def upgrade():
    for table in TABLES:
        op.drop_index(f"ix_{table}_owner_orcid", table_name=table)
        op.drop_column(table, "owner_orcid")


def downgrade():
    for table in reversed(TABLES):
        op.add_column(table, sa.Column("owner_orcid", sa.String(), nullable=True))
        op.execute(f'UPDATE {table} SET owner_orcid = u.orcid FROM "user" u WHERE u.id = {table}.owner_user_id')
        op.create_index(f"ix_{table}_owner_orcid", table, ["owner_orcid"])
