"""require_permission and permission_filter against a real Postgres.

Both depend on the `resource_role` enum comparing by declaration order, not alphabetically.
The two disagree completely:

    enum:         viewer < contributor < editor < admin < owner
    alphabetical: admin  < contributor < editor < owner < viewer

The model declares the column as str for SQLite's sake, so nothing in Python
enforces this — only Postgres does. SQLite cannot check it, which is why these
tests need a real server.
"""
import pytest
from sqlalchemy import select as sa_select, text
from sqlmodel import Session
from fastapi import HTTPException

from app.tables import Dataset
from app.auth.authorization import fetch_acl_rows, permission_filter, require_permission
from app.auth.permissions import (
    GroupMembership, Permission, PlatformRole, Principal, Role,
)
from tests.pg_fixture import LEAD, MEMBER, PLATFORM_ADMIN, SA, STAFF, principal_for, seed_permissions


@pytest.fixture(autouse=True)
def seeded(db_engine):
    seed_permissions(db_engine)


def visible(engine, principal, permission=Permission.READ):
    """Dataset unique_ids the filter admits."""
    with Session(engine) as session:
        stmt = sa_select(Dataset.unique_id).where(
            permission_filter(principal, Dataset, permission))
        return sorted(session.execute(stmt).scalars().all())


class TestEnumOrderingReachesSQL:
    def test_role_comparison_uses_enum_order(self, db_engine):
        """Postgres orders by declaration, and Role must match it exactly."""
        with Session(db_engine) as session:
            got = [r for (r,) in session.execute(text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'resource_role' ORDER BY e.enumsortorder")).all()]
        assert got == ["viewer", "contributor", "editor", "admin", "owner"]
        assert got == [r.db_value for r in Role], "Role and the DB enum disagree"

    @pytest.mark.parametrize("threshold,expected", [
        (Role.VIEWER, {"viewer", "contributor", "editor", "admin", "owner"}),
        (Role.EDITOR, {"editor", "admin", "owner"}),
        (Role.OWNER, {"owner"}),
    ])
    def test_threshold_selects_the_right_roles(self, db_engine, threshold, expected):
        """Alphabetical ordering would put viewer above owner and admin below
        contributor — this is what catches that."""
        with Session(db_engine) as session:
            got = set(r for (r,) in session.execute(text(
                "SELECT DISTINCT permission::text FROM resourceacl WHERE permission >= :t"),
                {"t": threshold.db_value}).all())
        assert got <= expected, f"selected roles below {threshold.name}: {got - expected}"


class TestPermissionFilterMatchesEffectiveRole:
    """The filter is a decomposition of MIN/MAX into SQL. If it ever disagrees
    with effective_role, list endpoints leak or hide rows relative to the
    single-resource check on the same data."""

    @pytest.mark.parametrize("orcid", [LEAD, MEMBER, STAFF, SA])
    @pytest.mark.parametrize("permission", [Permission.READ, Permission.EDIT, Permission.DELETE])
    def test_filter_agrees_with_per_resource_check(self, db_engine, orcid, permission):
        from app.auth.permissions import has_permission

        principal = principal_for(db_engine, orcid)
        by_filter = set(visible(db_engine, principal, permission))

        with Session(db_engine) as session:
            all_ids = session.execute(sa_select(Dataset.unique_id)).scalars().all()
            by_check = {
                mfid for mfid in all_ids
                if has_permission(principal, fetch_acl_rows(session, mfid), permission)
            }

        assert by_filter == by_check, (
            f"{orcid} / {permission.value}: filter and per-resource check disagree on "
            f"{by_filter ^ by_check}"
        )


class TestRequirePermission:
    def test_allows_when_permitted(self, db_engine):
        with Session(db_engine) as session:
            role = require_permission(session, principal_for(db_engine, MEMBER),
                                      "ds-priv", Permission.DELETE)
        assert role is Role.OWNER

    def test_raises_403_when_not(self, db_engine):
        with Session(db_engine) as session:
            with pytest.raises(HTTPException) as exc:
                require_permission(session, principal_for(db_engine, STAFF),
                                   "ds-priv", Permission.READ)
        assert exc.value.status_code == 403

    def test_member_can_edit_but_not_delete_a_peers_dataset(self, db_engine):
        p = principal_for(db_engine, MEMBER)
        with Session(db_engine) as session:
            require_permission(session, p, "ds-pub", Permission.EDIT)   # no raise
            with pytest.raises(HTTPException):
                require_permission(session, p, "ds-pub", Permission.DELETE)

    def test_platform_admin_short_circuits(self, db_engine):
        """Returns None: their access has no effective role behind it."""
        admin = Principal(user_id="x", platform_role=PlatformRole.ADMIN)
        with Session(db_engine) as session:
            assert require_permission(session, admin, "ds-priv", Permission.DELETE) is None

    def test_unknown_resource_is_denied_not_crashed(self, db_engine):
        with Session(db_engine) as session:
            with pytest.raises(HTTPException) as exc:
                require_permission(session, principal_for(db_engine, LEAD),
                                   "does-not-exist", Permission.READ)
        assert exc.value.status_code == 403


class TestFilterEdgeCases:
    def test_platform_admin_sees_everything(self, db_engine):
        admin = Principal(user_id="x", platform_role=PlatformRole.ADMIN)
        with Session(db_engine) as session:
            total = len(session.execute(sa_select(Dataset.unique_id)).scalars().all())
        assert len(visible(db_engine, admin)) == total

    def test_principal_with_no_groups_sees_nothing(self, db_engine):
        assert visible(db_engine, Principal(user_id="nobody")) == []

    def test_standing_below_the_threshold_removes_the_group(self, db_engine):
        """A viewer in a project sees its data but cannot edit it, even though
        the project's grant is admin — the cap is on the Python side."""
        with Session(db_engine) as session:
            gid = session.execute(text(
                "SELECT id FROM accessgroup WHERE group_name = 'proj_x'")).scalar()
        viewer = Principal(user_id="v",
                           groups=(GroupMembership(gid, "proj_x", Role.VIEWER),))
        assert visible(db_engine, viewer, Permission.READ) != []
        assert visible(db_engine, viewer, Permission.EDIT) == []


def test_one_owner_per_group_is_enforced(db_engine):
    """A second owner in a group is refused by the database, not only by application code."""
    from sqlalchemy.exc import IntegrityError

    with Session(db_engine) as session:
        gid = session.execute(text("SELECT id FROM accessgroup WHERE group_name = 'proj_x'")).scalar()
        uid = session.execute(text('SELECT id FROM "user" WHERE orcid = :o'), {"o": STAFF}).scalar()
        with pytest.raises(IntegrityError):
            session.execute(text("INSERT INTO useraccessgrouplink (user_id, accessgroup_id, role) VALUES (:u, :g, 'owner')"), {"u": uid, "g": gid})
            session.flush()


class TestLoadPrincipal:
    """The real authentication query against PostgreSQL; route tests override authorize_user."""

    def test_reads_standings_from_the_link_table(self, db_engine):
        assert principal_for(db_engine, LEAD).role_in("proj_x") is Role.OWNER
        assert principal_for(db_engine, LEAD).role_in(LEAD) is Role.OWNER
        assert principal_for(db_engine, MEMBER).role_in("proj_x") is Role.EDITOR

    def test_every_principal_is_in_the_public_group_as_viewer(self, db_engine):
        assert principal_for(db_engine, STAFF).role_in("public") is Role.VIEWER

    def test_platform_role_and_service_account_flag_are_carried(self, db_engine):
        assert principal_for(db_engine, PLATFORM_ADMIN).platform_role is PlatformRole.ADMIN
        assert principal_for(db_engine, MEMBER).platform_role is PlatformRole.NONE
        assert principal_for(db_engine, SA).is_service_account is True
        assert principal_for(db_engine, LEAD).is_service_account is False

    def test_principal_is_hashable_so_it_can_be_cached(self, db_engine):
        assert hash(principal_for(db_engine, LEAD)) == hash(principal_for(db_engine, LEAD))
