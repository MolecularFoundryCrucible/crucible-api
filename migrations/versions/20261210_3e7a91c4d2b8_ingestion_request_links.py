"""Require a file MFID, and link ingestion requests to their dataset and file with foreign keys. A key is
validated at once where no request names a missing record; elsewhere it is added NOT VALID, and
`python -m app.cli db orphans --commit` removes those requests and validates it."""
from alembic import op
import sqlalchemy as sa

revision = "3e7a91c4d2b8"
down_revision = "f5008beed6e8"
branch_labels = None
depends_on = None

KEYS = (
    ("ingestionrequest_dataset_mfid_fkey", "dataset_mfid", "dataset", "unique_id"),
    ("ingestionrequest_file_mfid_fkey", "file_mfid", "associatedfile", "mfid"),
)


def upgrade():
    op.alter_column("associatedfile", "mfid", nullable=False)
    bind = op.get_bind()
    for name, column, target, target_column in KEYS:
        op.create_foreign_key(name, "ingestionrequest", target, [column], [target_column], postgresql_not_valid=True)
        orphaned = bind.execute(sa.text(
            f"SELECT EXISTS (SELECT 1 FROM ingestionrequest t WHERE t.{column} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM {target} r WHERE r.{target_column} = t.{column}))"
        )).scalar()
        if not orphaned:
            op.execute(f"ALTER TABLE ingestionrequest VALIDATE CONSTRAINT {name}")


def downgrade():
    for name, *_ in reversed(KEYS):
        op.drop_constraint(name, "ingestionrequest", type_="foreignkey")
    op.alter_column("associatedfile", "mfid", nullable=True)
