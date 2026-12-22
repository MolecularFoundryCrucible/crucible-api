"""Remove the grants that gave each dataset's and sample's project access to it: access through a project is now inherited."""
import sqlalchemy as sa
from alembic import op

revision = "7d2c5a9f13e8"
down_revision = "e8b3f1c09a74"
branch_labels = None
depends_on = None

RECORDS = """(
    SELECT record.kind, record.unique_id, record.project_mfid, g.id AS group_id
    FROM (SELECT 'dataset' AS kind, unique_id, project_mfid FROM public.dataset
          UNION ALL SELECT 'sample', unique_id, project_mfid FROM public.sample) record
    JOIN public.accessgroup g ON g.group_name = record.project_mfid AND g.group_type = 'project')"""

UNEXPECTED = f"""
SELECT record.kind, record.unique_id, record.project_mfid, acl.permission
FROM {RECORDS} record
LEFT JOIN public.resourceacl acl ON acl.mfid = record.unique_id AND acl.accessgroup_id = record.group_id
WHERE acl.permission IS DISTINCT FROM 'admin'"""


def upgrade() -> None:
    count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM ({UNEXPECTED}) unexpected")).scalar()
    if count:
        raise RuntimeError(
            f"{count} datasets or samples do not grant their own project 'admin', so removing the grants would change who can reach them. "
            f"This migration removed no grants. Review them as docs/upgrading/4.5-to-4.6.md describes, then run the migrations again:\n{UNEXPECTED};")
    op.execute(f"DELETE FROM public.resourceacl acl USING {RECORDS} record WHERE acl.mfid = record.unique_id AND acl.accessgroup_id = record.group_id")
