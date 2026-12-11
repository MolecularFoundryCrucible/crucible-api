"""Key the six references to user.orcid by user.id alone: fill each empty user.id twin, let the old
columns be empty, require the twins of required references, and enforce one pending join request
and postprocessing idempotency on the twins. A later revision drops the old columns."""
from alembic import op

revision = "8face9ea4092"
down_revision = "b691daa39542"
branch_labels = None
depends_on = None

PAIRS = (
    ("hubtokenfamily", "user_unique_id", "user_id", True),
    ("hublogincode", "user_unique_id", "user_id", True),
    ("accessgroupjoinrequest", "requester_id", "requester_user_id", True),
    ("accessgroupjoinrequest", "reviewer_id", "reviewer_user_id", False),
    ("project", "project_lead_orcid", "lead_user_id", False),
    ("postprocessingrun", "requested_by", "requested_by_user_id", False),
)
PENDING = "one_pending_join_request_per_group_requester"
IDEMPOTENCY = "uq_postprocessingrun_idempotency"


def _indexes(requester, run_requester):
    op.create_index(PENDING, "accessgroupjoinrequest", ["accessgroup_id", requester], unique=True,
                    postgresql_where="status = 'pending'")
    op.create_index(IDEMPOTENCY, "postprocessingrun", [run_requester, "dataset_mfid", "idempotency_key"], unique=True,
                    postgresql_where="idempotency_key IS NOT NULL")


def _drop_indexes():
    op.drop_index(IDEMPOTENCY, table_name="postprocessingrun")
    op.drop_index(PENDING, table_name="accessgroupjoinrequest")


def upgrade():
    for table, old, twin, _ in PAIRS:
        op.execute(f'UPDATE {table} t SET {twin} = u.id FROM "user" u WHERE t.{twin} IS NULL AND t.{old} = u.orcid')
    for table, old, twin, required in PAIRS:
        if required:
            op.alter_column(table, old, nullable=True)
            op.alter_column(table, twin, nullable=False)
    _drop_indexes()
    _indexes("requester_user_id", "requested_by_user_id")


def downgrade():
    for table, old, twin, _ in PAIRS:
        op.execute(f'UPDATE {table} t SET {old} = u.orcid FROM "user" u WHERE t.{old} IS NULL AND t.{twin} = u.id')
    _drop_indexes()
    _indexes("requester_id", "requested_by")
    for table, old, twin, required in PAIRS:
        if required:
            op.alter_column(table, twin, nullable=True)
            op.alter_column(table, old, nullable=False)
