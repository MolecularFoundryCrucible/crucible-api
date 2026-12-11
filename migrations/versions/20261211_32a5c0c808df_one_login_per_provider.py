"""Allow one login per provider for each person, and drop the user_id index the new one covers."""
from alembic import op

revision = "32a5c0c808df"
down_revision = "633efc2e0d22"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index("ux_user_identity_one_per_issuer", "user_identity", ["user_id", "issuer"], unique=True)
    op.drop_index("ix_user_identity_user_id", table_name="user_identity")


def downgrade():
    op.create_index("ix_user_identity_user_id", "user_identity", ["user_id"])
    op.drop_index("ux_user_identity_one_per_issuer", table_name="user_identity")
