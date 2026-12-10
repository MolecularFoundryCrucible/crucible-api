"""Drop the columns and the table the API stopped using at 4.0: the project and instrument slugs and
names on datasets and samples, the dataset's sha256_hash_file_to_upload, project_lead_name and
userprojectlink. Downgrade restores them empty."""
from alembic import op
import sqlalchemy as sa

revision = "b691daa39542"
down_revision = "3e7a91c4d2b8"
branch_labels = None
depends_on = None

COLUMNS = (
    ("dataset", "project_id", sa.String(), "ix_dataset_project_id"),
    ("dataset", "instrument_id", sa.Integer(), "ix_dataset_instrument_id"),
    ("dataset", "instrument_name", sa.String(), None),
    ("dataset", "sha256_hash_file_to_upload", sa.String(), None),
    ("sample", "project_id", sa.String(), "ix_sample_project_id"),
    ("project", "project_lead_name", sa.String(), None),
)


def upgrade():
    op.drop_table("userprojectlink")
    for table, column, _, _ in COLUMNS:
        op.drop_column(table, column)


def downgrade():
    for table, column, column_type, index in COLUMNS:
        op.add_column(table, sa.Column(column, column_type, nullable=True))
        if index:
            op.create_index(index, table, [column])
    op.create_table(
        "userprojectlink",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", name="userprojectlink_user_id_fkey"), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("user_id", "project_id", name="userprojectlink_pkey"),
    )
