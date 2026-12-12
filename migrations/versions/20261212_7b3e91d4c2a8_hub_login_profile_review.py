"""Keep a first sign-in's verified login on its sign-in record while the person reviews their profile."""
import sqlalchemy as sa
from alembic import op

revision = "7b3e91d4c2a8"
down_revision = "626f0f9eccf1"
branch_labels = None
depends_on = None

COLUMNS = (
    ("review_token_hash", sa.String(64)),
    ("review_subject", sa.String(255)),
    ("review_given_name", sa.String(255)),
    ("review_family_name", sa.String(255)),
    ("review_label", sa.String(255)),
    ("review_auth_time", sa.DateTime(timezone=True)),
    ("reviewed_at", sa.DateTime(timezone=True)),
)


def upgrade():
    for name, kind in COLUMNS:
        op.add_column("hublogintransaction", sa.Column(name, kind, nullable=True))
    op.create_unique_constraint("uq_hublogintransaction_review_token_hash", "hublogintransaction", ["review_token_hash"])


def downgrade():
    op.drop_constraint("uq_hublogintransaction_review_token_hash", "hublogintransaction", type_="unique")
    for name, _ in reversed(COLUMNS):
        op.drop_column("hublogintransaction", name)
