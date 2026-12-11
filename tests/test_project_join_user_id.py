
from sqlmodel import Session, select

from app.tables import AccessGroup, AccessGroupJoinRequest, Project, Resource, ResourceACL, User, UserAccessGroupLink
from app.auth.permissions import AccessGroupType, PlatformRole

LEAD = "0000-0001-1111-1111"
REQUESTER = "0000-0002-2222-2222"
ADMIN = "0tmnyhfztdwc1000w2kspzsnh7"


def _setup(db_engine):
    with Session(db_engine) as session:
        lead, requester, admin = (User(first_name=n, last_name="X", email=None, unique_id=u, username=n.lower()) for n, u in (("Lead", LEAD), ("Req", REQUESTER), ("Admin", ADMIN)))
        session.add_all([lead, requester, admin])
        session.flush()
        project = Project(project_id="proj_x", organization="LBNL", lead_user_id=lead.id)
        session.add(project)
        session.flush()
        group = AccessGroup(group_name=project.unique_id, group_type=AccessGroupType.PROJECT.value)
        session.add(group)
        session.flush()
        session.add(UserAccessGroupLink(user_id=lead.id, accessgroup_id=group.id, role="owner"))
        session.add(Resource(mfid=project.unique_id, resource_type="project"))
        session.add(ResourceACL(mfid=project.unique_id, accessgroup_id=group.id, read=True, write=True, permission="owner"))
        session.commit()
        return project.unique_id


def test_join_request_names_the_people_by_internal_id(client, db_engine, auth_as):
    _setup(db_engine)
    auth_as(REQUESTER, platform_role=PlatformRole.NONE)
    request_id = client.post("/projects/proj_x/join_requests", json={}).json()["id"]
    auth_as(ADMIN, groups=[], platform_role=PlatformRole.ADMIN)
    assert client.patch(f"/join_requests/{request_id}", json={"status": "rejected"}).status_code == 200

    auth_as(REQUESTER, platform_role=PlatformRole.NONE)
    mine = client.get("/join_requests", params={"scope": "submitted"}).json()["items"]
    assert [(item["id"], item["requester_id"], item["reviewer_id"]) for item in mine] == [(request_id, REQUESTER, ADMIN)]
    assert client.get("/join_requests", params={"requester_id": REQUESTER}).json()["total"] == 1
    assert client.get("/join_requests", params={"requester_id": LEAD}).json()["total"] == 0
    with Session(db_engine) as session:
        row = session.get(AccessGroupJoinRequest, request_id)
        ids = {u.unique_id: u.id for u in session.exec(select(User)).all()}
        assert (row.requester_user_id, row.reviewer_user_id) == (ids[REQUESTER], ids[ADMIN])


def test_withdraw_checks_the_requester_by_internal_id(client, db_engine, auth_as):
    _setup(db_engine)
    auth_as(REQUESTER, platform_role=PlatformRole.NONE)
    request_id = client.post("/projects/proj_x/join_requests", json={}).json()["id"]
    response = client.post(f"/join_requests/{request_id}/withdraw")
    assert response.status_code == 200, response.text
    assert response.json()["capabilities"]["can_withdraw"] is False


def test_project_lead_is_read_from_the_lead_user(client, db_engine, auth_as):
    mfid = _setup(db_engine)
    auth_as(REQUESTER, platform_role=PlatformRole.NONE)
    detail = client.get(f"/projects/{mfid}").json()
    assert (detail["project_lead_orcid"], detail["lead"]["unique_id"]) == (LEAD, LEAD)
    listed = client.get("/projects", params={"project_id": "proj_x"}).json()["items"]
    assert [item["project_lead_orcid"] for item in listed] == [LEAD]


def test_adding_a_requester_directly_closes_their_request_by_internal_id(client, db_engine, auth_as):
    mfid = _setup(db_engine)
    auth_as(REQUESTER, platform_role=PlatformRole.NONE)
    request_id = client.post("/projects/proj_x/join_requests", json={}).json()["id"]
    auth_as(ADMIN, groups=[], platform_role=PlatformRole.ADMIN)
    response = client.post(f"/projects/{mfid}/users/{REQUESTER}")
    assert response.status_code == 200, response.text
    with Session(db_engine) as session:
        row = session.get(AccessGroupJoinRequest, request_id)
        admin_id = session.exec(select(User.id).where(User.unique_id == ADMIN)).one()
        assert (row.status, row.reviewer_user_id) == ("approved", admin_id)
