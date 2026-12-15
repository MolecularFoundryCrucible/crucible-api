"""POST /projects/{project_ref}/join_requests and the join-request review flow.

No test previously exercised these routes end to end, which is how a real
bug shipped unnoticed: AccessGroupJoinRequest.group_name FK'd to
accessgroup.group_name, but since the C4b rename that column holds a
project's MFID (Project.unique_id), not its project_id — the value these
routes actually write. Every insert here should have violated the FK on a
real (constraint-enforcing) database. Fixed by switching the FK to
accessgroup_id (an internal id, no label/MFID ambiguity to get wrong).
"""
import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.tables import AccessGroup, AccessGroupJoinRequest
from app.auth.permissions import PlatformRole


@pytest.fixture
def world(make, db_engine):
    lead, requester = make.person("lead"), make.person("req")
    project = make.project("proj_x", owner=lead, organization="LBNL")
    with Session(db_engine) as session:
        return lead, requester, session.exec(select(AccessGroup.id).where(AccessGroup.group_name == project.unique_id)).one()


def test_join_request_stores_accessgroup_id_not_a_label(client, db_engine, act_as, world):
    _, requester, ag_id = world
    act_as(requester)

    resp = client.post("/projects/proj_x/join_requests", json={"reason": "need access"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["group_name"] == "proj_x"

    with Session(db_engine) as session:
        req = session.exec(select(AccessGroupJoinRequest)).one()
        assert req.accessgroup_id == ag_id
        assert req.status == "pending"


def test_duplicate_pending_request_is_rejected_by_database(db_engine, world):
    _, requester, ag_id = world

    with Session(db_engine) as session:
        session.add(AccessGroupJoinRequest(
            accessgroup_id=ag_id,
            requester_user_id=requester.id,
            status="pending",
        ))
        session.commit()
        session.add(AccessGroupJoinRequest(
            accessgroup_id=ag_id,
            requester_user_id=requester.id,
            status="pending",
        ))
        with pytest.raises(IntegrityError):
            session.commit()


def test_service_account_cannot_use_project_lead_standing(client, act_as, world):
    lead, requester, _ = world
    act_as(requester)
    created = client.post("/projects/proj_x/join_requests", json={})
    request_id = created.json()["id"]

    act_as(lead, is_service_account=True)
    listed = client.get("/join_requests", params={"group_name": "proj_x"})
    reviewed = client.patch(f"/join_requests/{request_id}", json={"status": "approved"})

    assert listed.status_code == 200
    assert listed.json()["total"] == 0
    assert reviewed.status_code == 404


def test_platform_role_admin_can_list_and_review(client, make, act_as, world):
    act_as(world[1])
    created = client.post("/projects/proj_x/join_requests", json={})
    request_id = created.json()["id"]

    act_as(make.person("padmin", platform_role=PlatformRole.ADMIN))
    listed = client.get("/join_requests")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    reviewed = client.patch(f"/join_requests/{request_id}", json={"status": "approved"})
    assert reviewed.status_code == 200
