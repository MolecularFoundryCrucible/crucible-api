"""Add the group that publishes a project's records, make published projects private, and drop the unused visibility and access columns."""
from alembic import op

revision = "c4a91e7d52b6"
down_revision = "ba1d3e6ce8e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Fails when a group already has this name: its members and grants would become public.
    op.execute("INSERT INTO public.accessgroup (group_name, group_type) VALUES ('public_project', 'system')")
    # Publishing a project did not publish its records before, so nobody agreed to that for these.
    op.execute("""
        DELETE FROM public.resourceacl a USING public.accessgroup g, public.idtype r
        WHERE g.id = a.accessgroup_id AND g.group_name = 'public' AND g.group_type = 'system'
          AND r.mfid = a.mfid AND r.resource_type = 'project'
    """)
    op.drop_column("idtype", "public", schema="public")
    op.drop_column("dataset", "public", schema="public")
    op.drop_column("resourceacl", "read", schema="public")
    op.drop_column("resourceacl", "write", schema="public")
