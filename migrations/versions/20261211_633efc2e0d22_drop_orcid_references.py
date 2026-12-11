"""Drop the six columns that named a person by user.orcid, now read and written as user.id only,
with their foreign keys, indexes and the rollout triggers that filled user.id from them."""
from alembic import op
import sqlalchemy as sa

revision = "633efc2e0d22"
down_revision = "8face9ea4092"
branch_labels = None
depends_on = None

COLUMNS = (
    ("hubtokenfamily", "user_unique_id", "user_id", sa.String()),
    ("hublogincode", "user_unique_id", "user_id", sa.String()),
    ("project", "project_lead_orcid", "lead_user_id", sa.String()),
    ("accessgroupjoinrequest", "requester_id", "requester_user_id", sa.Text()),
    ("accessgroupjoinrequest", "reviewer_id", "reviewer_user_id", sa.Text()),
    ("postprocessingrun", "requested_by", "requested_by_user_id", sa.String()),
)
TRIGGERS = (
    ("hubtokenfamily", "fill_user_id", "fill_user_id_from_unique_id", "INSERT"),
    ("hublogincode", "fill_user_id", "fill_user_id_from_unique_id", "INSERT"),
    ("project", "fill_lead_user_id", "fill_project_lead_user_id", "INSERT OR UPDATE"),
    ("accessgroupjoinrequest", "fill_requester_user_id", "fill_accessgroupjoinrequest_requester_user_id", "INSERT OR UPDATE"),
    ("accessgroupjoinrequest", "fill_reviewer_user_id", "fill_accessgroupjoinrequest_reviewer_user_id", "INSERT OR UPDATE"),
    ("postprocessingrun", "fill_requested_by_user_id", "fill_postprocessingrun_requested_by_user_id", "INSERT"),
)
FUNCTIONS = {
    "fill_user_id_from_unique_id": """CREATE FUNCTION fill_user_id_from_unique_id() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.user_id IS NULL AND NEW.user_unique_id IS NOT NULL THEN
        SELECT id INTO NEW.user_id FROM "user" WHERE orcid = NEW.user_unique_id;
    END IF;
    RETURN NEW;
END
$$""",
    "fill_project_lead_user_id": """CREATE FUNCTION fill_project_lead_user_id() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.lead_user_id IS NULL
       OR TG_OP = 'UPDATE' AND NEW.project_lead_orcid IS DISTINCT FROM OLD.project_lead_orcid AND NEW.lead_user_id IS NOT DISTINCT FROM OLD.lead_user_id THEN
        NEW.lead_user_id := (SELECT id FROM "user" WHERE orcid = NEW.project_lead_orcid);
    END IF;
    RETURN NEW;
END
$$""",
    "fill_accessgroupjoinrequest_requester_user_id": """CREATE FUNCTION fill_accessgroupjoinrequest_requester_user_id() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.requester_user_id IS NULL
       OR TG_OP = 'UPDATE' AND NEW.requester_id IS DISTINCT FROM OLD.requester_id AND NEW.requester_user_id IS NOT DISTINCT FROM OLD.requester_user_id THEN
        NEW.requester_user_id := (SELECT id FROM "user" WHERE orcid = NEW.requester_id);
    END IF;
    RETURN NEW;
END
$$""",
    "fill_accessgroupjoinrequest_reviewer_user_id": """CREATE FUNCTION fill_accessgroupjoinrequest_reviewer_user_id() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.reviewer_user_id IS NULL
       OR TG_OP = 'UPDATE' AND NEW.reviewer_id IS DISTINCT FROM OLD.reviewer_id AND NEW.reviewer_user_id IS NOT DISTINCT FROM OLD.reviewer_user_id THEN
        NEW.reviewer_user_id := (SELECT id FROM "user" WHERE orcid = NEW.reviewer_id);
    END IF;
    RETURN NEW;
END
$$""",
    "fill_postprocessingrun_requested_by_user_id": """CREATE FUNCTION fill_postprocessingrun_requested_by_user_id() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.requested_by_user_id IS NULL
       OR TG_OP = 'UPDATE' AND NEW.requested_by IS DISTINCT FROM OLD.requested_by AND NEW.requested_by_user_id IS NOT DISTINCT FROM OLD.requested_by_user_id THEN
        NEW.requested_by_user_id := (SELECT id FROM "user" WHERE orcid = NEW.requested_by);
    END IF;
    RETURN NEW;
END
$$""",
}
FOREIGN_KEYS = (
    ("hubtokenfamily_user_unique_id_fkey", "hubtokenfamily", "user_unique_id", None),
    ("hublogincode_user_unique_id_fkey", "hublogincode", "user_unique_id", None),
    ("fk_project_lead_orcid", "project", "project_lead_orcid", None),
    ("fk_project_project_lead_orcid_user", "project", "project_lead_orcid", None),
    ("accessgroupjoinrequest_requester_id_fkey", "accessgroupjoinrequest", "requester_id", None),
    ("accessgroupjoinrequest_reviewer_id_fkey", "accessgroupjoinrequest", "reviewer_id", None),
    ("postprocessingrun_requested_by_fkey", "postprocessingrun", "requested_by", "SET NULL"),
)
INDEXES = (
    ("ix_hubtokenfamily_user_unique_id", "hubtokenfamily", "user_unique_id"),
    ("ix_hublogincode_user_unique_id", "hublogincode", "user_unique_id"),
    ("ix_agjr_requester_id", "accessgroupjoinrequest", "requester_id"),
)


def upgrade():
    for table, trigger, _, _ in TRIGGERS:
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function in FUNCTIONS:
        op.execute(f"DROP FUNCTION {function}()")
    for table, column, _, _ in COLUMNS:
        op.drop_column(table, column)


def downgrade():
    for table, column, twin, type_ in COLUMNS:
        op.add_column(table, sa.Column(column, type_, nullable=True))
        op.execute(f'UPDATE {table} t SET {column} = u.orcid FROM "user" u WHERE t.{twin} = u.id')
    for name, table, column, ondelete in FOREIGN_KEYS:
        op.create_foreign_key(name, table, "user", [column], ["orcid"], ondelete=ondelete)
    for name, table, column in INDEXES:
        op.create_index(name, table, [column])
    for definition in FUNCTIONS.values():
        op.execute(definition)
    for table, trigger, function, events in TRIGGERS:
        op.execute(f"CREATE TRIGGER {trigger} BEFORE {events} ON {table} FOR EACH ROW EXECUTE FUNCTION {function}()")
