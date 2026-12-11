"""Rename user.orcid to unique_id, which holds an MFID or, for older accounts, an ORCID."""
from alembic import op

revision = "626f0f9eccf1"
down_revision = "2e65c154c37d"
branch_labels = None
depends_on = None

FILL_FUNCTIONS = (
    "fill_deletionrequest_requester_user_id",
    "fill_deletionrequest_reviewer_user_id",
    "fill_deletionauditlog_requester_user_id",
    "fill_deletionauditlog_reviewer_user_id",
    "fill_instrument_owner_user_id",
    "fill_upload_sessions_user_id",
)


def _rename(old: str, new: str) -> None:
    bind = op.get_bind()
    op.alter_column("user", old, new_column_name=new)
    op.execute(f"ALTER INDEX ix_user_{old} RENAME TO ix_user_{new}")
    for name in FILL_FUNCTIONS:
        definition = bind.exec_driver_sql(f"SELECT pg_get_functiondef('{name}'::regproc)").scalar()
        bind.exec_driver_sql(definition.replace(f'"user" WHERE {old} = ', f'"user" WHERE {new} = '))


def upgrade():
    _rename("orcid", "unique_id")


def downgrade():
    _rename("unique_id", "orcid")
