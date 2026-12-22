"""Resource access grants: /resources/{mfid}/access.

Replaces the /access_groups pair, which could grant but never revoke, returned
group names without roles, and made callers know the internal group naming.
"""
import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app.tables import AccessGroup, Instrument, Project, ResourceACL
from app.auth.permissions import (
    PUBLIC_GROUP_NAME, AccessGroupType, GroupMembership, Principal, Role)

MFID = "ds-1"
OWNER_ORCID = "0000-0001-2345-6789"
FRIEND_ORCID = "0000-0002-3456-7890"
PROJ = "proj_x"


@pytest.fixture
def session(db_engine, make):
    ada = make.person("ada", unique_id=OWNER_ORCID)
    make.person("friend", unique_id=FRIEND_ORCID)
    make.project(PROJ, owner=ada)
    make.dataset(owner=ada, unique_id=MFID)
    with Session(db_engine) as s:
        yield s


def gid(session, name):
    return session.exec(select(AccessGroup).where(AccessGroup.group_name == name)).one().id


def owner(session):
    return Principal(user_id=OWNER_ORCID,
                     groups=(GroupMembership(gid(session, OWNER_ORCID), OWNER_ORCID, Role.OWNER),))


class TestAccessGrantRead:
    def test_describes_each_principal_type(self, session):
        from app.services.resources.access import access_grant_read as _access_grant_read
        proj = session.exec(select(Project).where(Project.project_id == PROJ)).one()
        owner_group = session.exec(select(AccessGroup).where(AccessGroup.group_name == OWNER_ORCID)).one()
        project_group = session.exec(select(AccessGroup).where(AccessGroup.group_name == proj.unique_id)).one()
        public_group = session.exec(select(AccessGroup).where(AccessGroup.group_name == PUBLIC_GROUP_NAME)).one()
        assert _access_grant_read(session, owner_group, "owner").principal_type == "user"
        assert _access_grant_read(session, project_group, "admin").principal_type == "project"
        assert _access_grant_read(session, public_group, "viewer").principal_type == "public"
        assert _access_grant_read(session, AccessGroup(group_name="admin", group_type=AccessGroupType.SYSTEM.value), "admin").principal_type == "system"
        assert _access_grant_read(session, AccessGroup(group_name="nothing-like-this"), "viewer").principal_type == "unknown"

    def test_distinguishes_service_accounts(self, session, make):
        from app.services.resources.access import access_grant_read as _access_grant_read
        service_account_group = session.get(AccessGroup, gid(session, make.service_account().unique_id))
        assert _access_grant_read(session, service_account_group, "contributor").principal_type == "service_account"

    def test_instrument_group_uses_the_instrument_mfid(self, session):
        from app.services.resources.access import access_grant_read as _access_grant_read
        instrument = Instrument(
            unique_id="0inst2knjast3h0008nyq9zps2c",
            instrument_id="beamline-1",
            instrument_name="Beamline 1",
            owner="LBNL",
            location="Berkeley",
        )
        instrument_group = AccessGroup(
            group_name=instrument.unique_id,
            group_type=AccessGroupType.INSTRUMENT.value,
        )
        session.add(instrument)
        session.add(instrument_group)
        session.commit()
        grant = _access_grant_read(session, instrument_group, "contributor")
        assert grant.principal_type == "instrument"
        assert grant.principal_id == instrument.unique_id
        assert grant.slug == "beamline-1"
        assert grant.display_name == "Beamline 1"


class TestResolveGrantee:
    def test_user_by_orcid(self, session):
        from app.api.routes.resources import _resolve_grantee
        ag, canonical = _resolve_grantee(session, "users", FRIEND_ORCID)
        assert canonical == FRIEND_ORCID and ag.group_name == FRIEND_ORCID

    def test_project_by_id(self, session):
        from app.api.routes.resources import _resolve_grantee
        proj = session.exec(select(Project).where(Project.project_id == PROJ)).one()
        ag, canonical = _resolve_grantee(session, "projects", PROJ)
        assert canonical == proj.unique_id and ag.group_name == proj.unique_id

    def test_unknown_project_is_404(self, session):
        from app.api.routes.resources import _resolve_grantee
        with pytest.raises(HTTPException) as exc:
            _resolve_grantee(session, "projects", "no-such-project")
        assert exc.value.status_code == 404

    def test_a_username_cannot_be_read_as_a_project(self, session):
        """Typed path segments are what stop the namespaces colliding."""
        from app.api.routes.resources import _resolve_grantee
        with pytest.raises(HTTPException):
            _resolve_grantee(session, "projects", FRIEND_ORCID)

    def test_service_account_resolves_by_mfid(self, session, make):
        """An SA's identity is an mfid, not an ORCID — is_orcid rejects it, so
        it would otherwise fall through to a username lookup and 404."""
        from app.api.routes.resources import _resolve_grantee
        sa_id = make.service_account().unique_id
        ag, canonical = _resolve_grantee(session, "users", sa_id)
        assert canonical == sa_id


def proj_gid(session):
    proj = session.exec(select(Project).where(Project.project_id == PROJ)).one()
    return gid(session, proj.unique_id)


class TestManageAclCap:
    def test_owner_may_grant_anything_up_to_owner(self, session):
        from app.auth.authorization import require_grant
        require_grant(session, owner(session), MFID, Role.EDITOR, current=None)
        require_grant(session, owner(session), MFID, Role.OWNER, current=None)

    def test_a_mere_editor_cannot_manage_acls_at_all(self, session):
        from app.auth.authorization import require_grant
        session.add(ResourceACL(mfid=MFID, accessgroup_id=proj_gid(session),
                                read=True, write=True, permission=Role.EDITOR.db_value))
        session.commit()
        p = Principal(user_id="x",
                      groups=(GroupMembership(proj_gid(session), PROJ, Role.EDITOR),))
        with pytest.raises(HTTPException):
            require_grant(session, p, MFID, Role.VIEWER, current=None)
