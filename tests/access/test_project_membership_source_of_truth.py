"""Project membership is the user's standing in the project's access group, keyed by the project MFID."""
from sqlmodel import Session

from app.services.resources.projects import is_project_member
from app.auth.permissions import Role


def test_real_access_group_standing_is_membership(db_engine, make):
    user = make.person("ada")
    make.project("proj_a", owner=make.person("lead"), members=[(user, Role.CONTRIBUTOR)])
    with Session(db_engine) as session:
        assert is_project_member(user.id, "proj_a", session) is True


def test_access_group_viewer_standing_is_membership(db_engine, make):
    user = make.person("ada")
    make.project("proj_c", owner=make.person("lead"), members=[(user, Role.VIEWER)])
    with Session(db_engine) as session:
        assert is_project_member(user.id, "proj_c", session) is True


def test_members_find_the_metadata_of_their_projects_records(client, make, act_as):
    lead, member, stranger = make.person("lead"), make.person("ada"), make.person("stan")
    project = make.project("proj_d", owner=lead, members=[(member, Role.VIEWER)])
    act_as(lead)
    mfid = client.post("/datasets", json={"dataset_name": "scan", "project_mfid": project.unique_id}).json()["unique_id"]
    assert client.post(f"/resources/{mfid}/metadata", json={"mode": "cryogenic"}).status_code == 200

    def found(user):
        act_as(user)
        return [item["unique_id"] for item in client.get("/resources/metadata/search", params={"q": "cryogenic"}).json()["items"]]

    assert found(member) == [mfid]
    assert found(stranger) == []
