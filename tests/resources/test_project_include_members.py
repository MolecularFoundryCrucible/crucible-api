"""GET /projects/{proj_id}?include_members= -- members-only, public-safe
(no email) member list enriched with role. Also covers the is_member bug
this uncovered: it compared the caller's group_name against proj_id (the
mutable label), but project groups have been keyed by Project.unique_id
(the MFID) since the C4b rename, so a real member's own group_name never
matched -- is_member was effectively always False for real members, only
ever True for the literal 'admin' bypass group. Fixed by comparing against
the project's own unique_id instead.
"""
from sqlmodel import Session

from app.services.resources.access import set_public
from app.tables import AccessGroup, Project, Resource, ResourceACL, ScientificMetadataBinary, User, UserAccessGroupLink
from app.auth.permissions import PlatformRole, Role


def _setup(db_engine):
    with Session(db_engine) as session:
        lead = User(first_name="A", last_name="Lead", email="lead@x.com", unique_id="0000-0001-1111-1111")
        member = User(first_name="B", last_name="Member", email="member@x.com", unique_id="0000-0002-2222-2222")
        outsider = User(first_name="C", last_name="Outsider", email="outsider@x.com", unique_id="0000-0003-3333-3333")
        session.add(lead)
        session.add(member)
        session.add(outsider)
        session.flush()
        proj = Project(project_id="proj_x", organization="LBNL", lead_user_id=lead.id)
        session.add(proj)
        session.commit()
        session.refresh(proj)
        session.refresh(lead)
        session.refresh(member)

        ag = AccessGroup(group_name=proj.unique_id)
        session.add(ag)
        session.commit()
        session.refresh(ag)

        session.add(Resource(mfid=proj.unique_id, resource_type="project"))
        session.flush()
        session.add(ResourceACL(mfid=proj.unique_id, accessgroup_id=ag.id, read=True, write=True, permission="owner"))
        session.add(UserAccessGroupLink(user_id=lead.id, accessgroup_id=ag.id, role="owner"))
        session.add(UserAccessGroupLink(user_id=member.id, accessgroup_id=ag.id, role="contributor"))
        session.commit()
        return ag.id, proj.unique_id


def test_member_sees_public_safe_member_list(client, db_engine, auth_as):
    ag_id, mfid = _setup(db_engine)
    auth_as("0000-0002-2222-2222", groups=[(mfid, ag_id, Role.CONTRIBUTOR)])

    resp = client.get("/projects/proj_x", params={"include_members": True})
    assert resp.status_code == 200, resp.text
    members = resp.json()["members"]
    assert members is not None
    by_id = {m["unique_id"]: m for m in members}
    assert set(by_id) == {"0000-0001-1111-1111", "0000-0002-2222-2222"}
    assert by_id["0000-0001-1111-1111"]["role"] == "owner"
    assert by_id["0000-0002-2222-2222"]["role"] == "contributor"
    assert "email" not in by_id["0000-0001-1111-1111"]


def test_non_member_gets_no_member_list(client, db_engine, auth_as):
    ag_id, mfid = _setup(db_engine)
    auth_as("0000-0003-3333-3333", platform_role=PlatformRole.NONE)

    resp = client.get("/projects/proj_x", params={"include_members": True})
    assert resp.status_code == 200, resp.text
    assert resp.json()["members"] is None


def test_member_list_omitted_without_the_flag(client, db_engine, auth_as):
    ag_id, mfid = _setup(db_engine)
    auth_as("0000-0002-2222-2222", groups=[(mfid, ag_id, Role.CONTRIBUTOR)])

    resp = client.get("/projects/proj_x")
    assert resp.status_code == 200, resp.text
    assert resp.json()["members"] is None


def test_member_sees_lead_without_email(client, db_engine, auth_as):
    ag_id, mfid = _setup(db_engine)
    auth_as("0000-0002-2222-2222", groups=[(mfid, ag_id, Role.CONTRIBUTOR)])

    resp = client.get("/projects/proj_x")
    assert resp.status_code == 200, resp.text
    assert "email" not in resp.json()["lead"]


def test_outsider_sees_lead_without_email(client, db_engine, auth_as):
    ag_id, mfid = _setup(db_engine)
    auth_as("0000-0003-3333-3333", platform_role=PlatformRole.NONE)

    resp = client.get("/projects/proj_x")
    assert resp.status_code == 200, resp.text
    assert "email" not in resp.json()["lead"]


def test_a_public_project_shares_its_metadata_but_not_its_members_or_settings(client, db_engine, make, act_as):
    mfid = make.project("proj_pub", owner=make.person("lead")).unique_id
    with Session(db_engine) as session:
        session.add(ScientificMetadataBinary(unique_id=mfid, scientific_metadata={"beamline": "12.0"}))
        set_public(session, mfid, True)
        session.commit()
    act_as(make.person("outsider"))

    params = {"include_members": True, "include_metadata": True}
    listed = client.get("/projects", params=params | {"project_id": "proj_pub"}).json()["items"][0]
    for project in (client.get("/projects/proj_pub", params=params).json(), listed):
        assert project["scientific_metadata"] == {"beamline": "12.0"}
        assert project["members"] is None
    assert client.get("/projects/proj_pub/users").status_code == 403
    assert client.get("/projects/proj_pub/settings").status_code == 403
