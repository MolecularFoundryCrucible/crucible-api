"""A project has exactly one owner, changed only via
POST /resources/{mfid}/transfer_ownership -- POST/PATCH
/projects/{proj_id}/users/{orcid} must refuse to appoint or touch owner
standing, even when the caller is the current owner. Before this fix, an
owner could grant a second member OWNER via either route (can_grant only
blocks granting *above* your own role, and OWNER isn't above OWNER),
silently desyncing Project.project_lead_orcid from who actually holds
owner standing.
"""
import pytest
from sqlmodel import Session, select

from app.tables import AccessGroup, UserAccessGroupLink
from app.auth.permissions import AccessGroupType, Role


@pytest.fixture
def people(make, act_as):
    lead, member, newcomer = make.person("lead"), make.person("member"), make.person("newcomer")
    make.project("proj_x", owner=lead, members=[(member, Role.CONTRIBUTOR)], organization="LBNL")
    act_as(lead)
    return lead, member, newcomer


def project_role(db_engine, user):
    with Session(db_engine) as session:
        return session.exec(select(UserAccessGroupLink.role).join(AccessGroup).where(
            UserAccessGroupLink.user_id == user.id, AccessGroup.group_type == AccessGroupType.PROJECT.value)).one_or_none()


def test_cannot_appoint_a_new_owner_via_post(client, db_engine, people):
    newcomer = people[2]
    resp = client.post(f"/projects/proj_x/users/{newcomer.unique_id}", params={"role": Role.OWNER.db_value})
    assert resp.status_code == 409
    # No membership row was created for the would-be co-owner.
    assert project_role(db_engine, newcomer) is None


def test_cannot_promote_an_existing_member_to_owner_via_patch(client, db_engine, people):
    member = people[1]
    resp = client.patch(f"/projects/proj_x/users/{member.unique_id}", params={"role": Role.OWNER.db_value})
    assert resp.status_code == 409
    assert project_role(db_engine, member) == "contributor"  # unchanged


def test_cannot_demote_the_owner_via_patch(client, db_engine, people):
    """Even the owner acting on their own entry must go through transfer,
    not a bare role edit down from owner."""
    lead = people[0]
    resp = client.patch(f"/projects/proj_x/users/{lead.unique_id}", params={"role": Role.ADMIN.db_value})
    assert resp.status_code == 409
    assert project_role(db_engine, lead) == "owner"  # unchanged


def test_ordinary_role_changes_still_work(client, people):
    resp = client.patch(f"/projects/proj_x/users/{people[1].unique_id}", params={"role": Role.EDITOR.db_value})
    assert resp.status_code == 200, resp.text
