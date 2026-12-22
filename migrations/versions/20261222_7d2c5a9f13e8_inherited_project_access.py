"""Remove the grants that gave each dataset's and sample's project access to it: access through a project is now inherited."""
import sqlalchemy as sa
from alembic import op

revision = "7d2c5a9f13e8"
down_revision = "e8b3f1c09a74"
branch_labels = None
depends_on = None

RECORDS = """(
    SELECT record.unique_id, g.id AS group_id
    FROM (SELECT unique_id, project_mfid FROM public.dataset UNION ALL SELECT unique_id, project_mfid FROM public.sample) record
    JOIN public.accessgroup g ON g.group_name = record.project_mfid AND g.group_type = 'project')"""

UNEXPECTED = f"""
SELECT record.unique_id FROM {RECORDS} record
WHERE NOT EXISTS (SELECT 1 FROM public.resourceacl acl
                  WHERE acl.mfid = record.unique_id AND acl.accessgroup_id = record.group_id AND acl.permission = 'admin')"""

ALLOW = f"""
INSERT INTO public.resourceacl (mfid, accessgroup_id, permission) SELECT unique_id, group_id, 'admin' FROM {RECORDS} record
ON CONFLICT (mfid, accessgroup_id) DO UPDATE SET permission = 'admin'"""


def upgrade() -> None:
    count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM ({UNEXPECTED}) unexpected")).scalar()
    if count:
        raise RuntimeError(
            f"{count} datasets or samples do not grant 'admin' to their own project, so this migration would give the project's members "
            f"access they do not have now. List them with:\n{UNEXPECTED};\n\nIf the members should get access, run this and then the "
            f"migrations again; otherwise first set project_mfid to null on those records:\n{ALLOW};")
    op.execute(f"DELETE FROM public.resourceacl acl USING {RECORDS} record WHERE acl.mfid = record.unique_id AND acl.accessgroup_id = record.group_id")
