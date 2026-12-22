"""Project routes check permission against the project resource ACL."""
import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app.tables import (
    AccessGroup, Project, Resource, ResourceACL, User, UserAccessGroupLink)
from app.auth.authorization import fetch_acl_rows, require_permission
from app.services.resources.capabilities import record_capabilities
from app.auth.permissions import GroupMembership, Permission, PlatformRole, Principal, Role

PROJ = "proj_x"
GID = 1000


@pytest.fixture
def session(db_engine):
    with Session(db_engine) as s:
        s.add(User(first_name="L", last_name="Lead", email="lead@x", unique_id="0-1"))
        s.flush()
        s.add(AccessGroup(id=GID, group_name=PROJ))
        s.add(Project(unique_id=PROJ, project_id=PROJ, organization="LBNL"))
        s.commit()
        yield s


def migrated(session):
    """Give the project its resource row and self-granting ACL entry."""
    session.add(Resource(mfid=PROJ, resource_type="project"))
    session.add(ResourceACL(mfid=PROJ, accessgroup_id=GID, read=True, write=True,
                            permission=Role.OWNER.db_value))
    session.commit()


def member(role):
    return Principal(user_id="0000-0001", groups=(GroupMembership(GID, PROJ, role),))


class TestAfterMigration:
    """Effective role on a project equals standing in its group, because the
    project grants its own group `owner`."""

    @pytest.mark.parametrize("standing,permission,allowed", [
        (Role.VIEWER, Permission.READ, True),
        (Role.VIEWER, Permission.EDIT, False),
        (Role.CONTRIBUTOR, Permission.EDIT, False),
        (Role.EDITOR, Permission.EDIT, True),
        (Role.ADMIN, Permission.EDIT, True),
        (Role.OWNER, Permission.TRANSFER, True),
        (Role.ADMIN, Permission.TRANSFER, False),
    ])
    def test_standing_decides(self, session, standing, permission, allowed):
        migrated(session)
        principal = member(standing)
        acl_rows = fetch_acl_rows(session, PROJ)
        if allowed:
            require_permission(
                None, principal, PROJ, permission, acl_rows=acl_rows)
        else:
            with pytest.raises(HTTPException):
                require_permission(
                    None, principal, PROJ, permission, acl_rows=acl_rows)

        capabilities = record_capabilities(session, principal, "project", PROJ, acl_rows=acl_rows)
        assert capabilities.can_edit is (standing >= Role.EDITOR)
        assert capabilities.can_manage_access is (standing >= Role.ADMIN)
        assert capabilities.can_change_status is (standing >= Role.EDITOR)
        assert capabilities.can_transfer is (standing >= Role.OWNER)
        assert capabilities.max_grant_role == ("admin" if standing >= Role.ADMIN else None)

    def test_non_member_is_denied(self, session):
        migrated(session)
        outsider = Principal(user_id="0000-0009",
                             groups=(GroupMembership(99, "other", Role.OWNER),))
        with pytest.raises(HTTPException):
            require_permission(session, outsider, PROJ, Permission.READ)

    def test_platform_admin_always_passes(self, session):
        migrated(session)
        admin = Principal(user_id="a", platform_role=PlatformRole.ADMIN)
        require_permission(session, admin, PROJ, Permission.TRANSFER)


class TestMissingAcl:
    def test_group_member_is_denied(self, session):
        with pytest.raises(HTTPException):
            require_permission(session, member(Role.OWNER), PROJ, Permission.READ)

    def test_admin_group_member_is_denied(self, session):
        p = Principal(user_id="0000-0001",
                      groups=(GroupMembership(2, "admin", Role.VIEWER),))
        with pytest.raises(HTTPException):
            require_permission(session, p, PROJ, Permission.READ)

    def test_platform_admin_is_allowed(self, session):
        admin = Principal(user_id="a", platform_role=PlatformRole.ADMIN)
        require_permission(session, admin, PROJ, Permission.READ)


def test_new_members_get_contributor_not_null(session):
    """A null standing fails closed to viewer, so appending via the
    relationship would have left new members read-only."""
    from app.services.users import sql_add_user_to_access_group

    session.add(User(first_name="A", last_name="B", email="a@x", unique_id="0000-0002"))
    session.commit()
    sql_add_user_to_access_group("0000-0002", PROJ, session)
    session.commit()

    link = session.exec(select(UserAccessGroupLink)).first()
    assert link.role == Role.CONTRIBUTOR.db_value


class TestGrantCap:
    def test_admin_cannot_demote_the_owner(self, session):
        from app.auth.authorization import require_grant
        migrated(session)
        with pytest.raises(HTTPException):
            require_grant(session, member(Role.ADMIN), PROJ, Role.VIEWER, current=Role.OWNER)

    def test_platform_admin_bypasses_the_cap(self, session):
        from app.auth.authorization import require_grant
        migrated(session)
        admin = Principal(user_id="a", platform_role=PlatformRole.ADMIN)
        require_grant(
            session,
            admin,
            PROJ,
            Role.OWNER,
            current=Role.OWNER,
        )
