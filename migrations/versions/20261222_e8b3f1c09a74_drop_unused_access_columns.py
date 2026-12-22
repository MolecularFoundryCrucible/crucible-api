"""Drop the visibility and access columns that no longer decide anything."""
from alembic import op

revision = "e8b3f1c09a74"
down_revision = "ba1d3e6ce8e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("idtype", "public", schema="public")
    op.drop_column("dataset", "public", schema="public")
    op.drop_column("resourceacl", "read", schema="public")
    op.drop_column("resourceacl", "write", schema="public")
