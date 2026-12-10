"""Shared PostgreSQL scaffolding for the tests.

Not a conftest: imported by conftest for `db_engine` and by the modules that build their own engines.
Every session needs CRUCIBLE_TEST_PG_URL naming a database on a pgvector server, as a role allowed to
create databases and extensions (the migrations create vector and pg_trgm), and fails at start without one:

    docker run -d --rm --name crucible-pg-test --shm-size=1g -e POSTGRES_PASSWORD=test -p 55432:5432 \\
        pgvector/pgvector:0.8.1-pg17 -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=300
    docker exec crucible-pg-test psql -U postgres -c "CREATE DATABASE crucible_pg_test"

    CRUCIBLE_TEST_PG_URL=postgresql+psycopg2://postgres:test@127.0.0.1:55432/crucible_pg_test \\
        uv run pytest -q -n auto
"""
import os
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.tables import AccessGroup, Dataset, Project, Resource, ResourceACL, User, UserAccessGroupLink
from tests.people import internal_id

PG_URL = os.getenv("CRUCIBLE_TEST_PG_URL")

LEAD, MEMBER, STAFF, PLATFORM_ADMIN, SA = (
    "0000-0001", "0000-0002", "0000-0003", "0000-0004", "0000-0009")


@contextmanager
def throwaway_database():
    """An engine on a new, empty database on the CRUCIBLE_TEST_PG_URL server, dropped afterwards."""
    admin = create_engine(make_url(PG_URL).set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=StaticPool)
    name = "crucible_test_" + uuid4().hex[:12]
    with admin.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(hashtext(:name))"), {"name": name})
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(make_url(PG_URL).set(database=name))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
            connection.execute(text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": name})
        admin.dispose()


# Each database a session creates is held by a session-level advisory lock on its name, taken on the
# admin connection before CREATE DATABASE: a live template or an unused clone has no connection of its
# own, and the lock tells another session's start-up cleanup to leave it alone.
_LEFTOVER = r"^crucible_(t_[0-9a-f]{16}|test_[0-9a-f]{12}|tpl_\w+_[0-9a-f]{6})$"


def template_database(worker_id):
    """A migrated template database for this worker, after dropping the databases interrupted sessions
    left behind. Returns an admin engine on the server's `postgres` database, the server URL and the
    template's name; the admin engine keeps one connection, which holds the locks."""
    url = make_url(PG_URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=StaticPool)
    name = f"crucible_tpl_{worker_id}_{uuid4().hex[:6]}"
    with admin.connect() as connection:
        for (leftover,) in connection.execute(text("SELECT datname FROM pg_database WHERE datname ~ :pattern"), {"pattern": _LEFTOVER}).all():
            if connection.execute(text("SELECT pg_try_advisory_lock(hashtext(:name))"), {"name": leftover}).scalar():
                connection.execute(text(f'DROP DATABASE IF EXISTS "{leftover}" WITH (FORCE)'))
                connection.execute(text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": leftover})
        connection.execute(text("SELECT pg_advisory_lock(hashtext(:name))"), {"name": name})
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    from app.cli.db import upgrade_database

    engine = create_engine(url.set(database=name))
    try:
        upgrade_database(engine)
    except BaseException:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()
        raise
    engine.dispose()
    return admin, url, name


@contextmanager
def clone_database(admin, url, template):
    """An engine on a new copy of the template database, dropped afterwards."""
    name = "crucible_t_" + uuid4().hex[:16]
    with admin.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(hashtext(:name))"), {"name": name})
        connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{template}"'))
    engine = create_engine(url.set(database=name))
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
            connection.execute(text("SELECT pg_advisory_unlock(hashtext(:name))"), {"name": name})


def _add_one_at_a_time(session, rows):
    # user.platform_role and accessgroup.group_type are PostgreSQL enums but plain strings in the
    # models, and a multi-row insert casts every value to the model's type, which PostgreSQL refuses.
    for row in rows:
        session.add(row)
        session.flush()


def seed_permissions(engine):
    """A project with a lead and a member, a beamline scientist outside it, a platform admin, and an
    instrument service account, with a public and a private dataset:

    - proj_x: LEAD owner, MEMBER editor; it grants admin on both datasets.
    - ds-pub (LEAD's, public): the instrument group xrd-1 (SA, contributor) grants contributor.
    - ds-priv (MEMBER's, private): a typo group nobody is in grants editor.
    """
    with Session(engine) as session:
        users = {
            LEAD: User(first_name="Lead", last_name="PI", email="a@x", unique_id=LEAD),
            MEMBER: User(first_name="Post", last_name="Doc", email="b@x", unique_id=MEMBER),
            STAFF: User(first_name="Beam", last_name="Sci", email="c@x", unique_id=STAFF),
            PLATFORM_ADMIN: User(first_name="Plat", last_name="Adm", email="d@x", unique_id=PLATFORM_ADMIN, platform_role="admin"),
            SA: User(first_name="", last_name="", email=None, unique_id=SA, is_service_account=True),
        }
        _add_one_at_a_time(session, users.values())
        session.add(Project(unique_id="proj_x", project_id="proj_x", organization="LBNL", status="active", title="X", project_lead_orcid=LEAD))
        groups = {orcid: AccessGroup(group_name=orcid, group_type="identity") for orcid in users}
        groups.update({
            "proj_x": AccessGroup(group_name="proj_x", group_type="project"),
            "xrd-1": AccessGroup(group_name="xrd-1", group_type="instrument"),
            "xrd-typo": AccessGroup(group_name="xrd-typo", group_type="instrument"),
        })
        _add_one_at_a_time(session, groups.values())
        memberships = [(orcid, orcid, "owner") for orcid in users] + [
            (LEAD, "proj_x", "owner"), (MEMBER, "proj_x", "editor"), (SA, "xrd-1", "contributor"),
        ]
        session.add_all([UserAccessGroupLink(user_id=users[orcid].id, accessgroup_id=groups[name].id, role=role) for orcid, name, role in memberships])
        public_id = session.execute(text("SELECT id FROM accessgroup WHERE group_name = 'public'")).scalar_one()
        for mfid, owner, public in (("ds-pub", LEAD, True), ("ds-priv", MEMBER, False)):
            session.add(Resource(mfid=mfid, resource_type="dataset", public=public))
            session.add(Dataset(unique_id=mfid, dataset_name=mfid, public=public, project_mfid="proj_x", owner_orcid=owner))
        session.flush()
        grants = [
            ("ds-pub", groups[LEAD].id, "owner"), ("ds-pub", groups["proj_x"].id, "admin"),
            ("ds-pub", groups["xrd-1"].id, "contributor"), ("ds-pub", public_id, "viewer"),
            ("ds-priv", groups[MEMBER].id, "owner"), ("ds-priv", groups["proj_x"].id, "admin"),
            ("ds-priv", groups["xrd-typo"].id, "editor"),
        ]
        session.add_all([ResourceACL(mfid=mfid, accessgroup_id=group_id, read=True, write=role != "viewer", permission=role) for mfid, group_id, role in grants])
        session.commit()


def principal_for(engine, orcid):
    from app.auth import authentication

    # The public group's id is cached per process; look it up in this database, then restore.
    cached, authentication._PUBLIC_GROUP_ID = authentication._PUBLIC_GROUP_ID, authentication._UNSET
    try:
        with Session(engine) as session:
            return authentication.load_principal(session, internal_id(session, orcid))
    finally:
        authentication._PUBLIC_GROUP_ID = cached
