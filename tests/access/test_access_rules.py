import pytest
from sqlmodel import Session, select

from app.tables import Dataset, Resource, ResourceACL, User, UserAccessGroupLink
from tests.worlds.projects import ALICE, BOB, CONTRIBUTOR, EDITOR, OWNER


@pytest.fixture
def dataset(team_projects, db_engine):
    group_id, mfid = team_projects["films"]
    with Session(db_engine) as session:
        session.add_all([Resource(mfid="ds-films", resource_type="dataset"), Dataset(unique_id="ds-films", dataset_name="d", project_mfid=mfid)])
        session.add(ResourceACL(mfid="ds-films", accessgroup_id=group_id, read=True, write=True, permission="admin"))
        session.commit()
    return "ds-films"


def acl(db_engine, mfid):
    with Session(db_engine) as session:
        return sorted((row.accessgroup_id, row.permission) for row in session.exec(select(ResourceACL).where(ResourceACL.mfid == mfid)))


@pytest.mark.parametrize("method, path", [
    ("put", "/resources/{project}/access/users/" + ALICE),
    ("delete", "/resources/{project}/access/users/" + ALICE),
    ("put", "/resources/{project}/access/projects/bulk"),
])
def test_project_access_goes_through_membership(act, team_projects, db_engine, method, path):
    project = team_projects["films"][1]
    before = acl(db_engine, project)
    url = path.format(project=project, bulk=team_projects["bulk"][1])
    client = act(OWNER)
    response = getattr(client, method)(url, **({"json": {"permission": "editor"}} if method == "put" else {}))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "use_project_members"
    assert acl(db_engine, project) == before


@pytest.mark.parametrize("method, body", [("put", {"permission": "viewer"}), ("delete", None)])
def test_a_records_own_project_grant_follows_its_assignment(act, team_projects, db_engine, dataset, method, body):
    before = acl(db_engine, dataset)
    response = getattr(act(OWNER), method)(f"/resources/{dataset}/access/projects/films", **({"json": body} if body else {}))
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "owning_project_grant"
    assert acl(db_engine, dataset) == before


def test_records_can_still_be_shared_with_other_projects(act, team_projects, db_engine, dataset):
    client = act(OWNER)
    assert client.put(f"/resources/{dataset}/access/projects/bulk", json={"permission": "viewer"}).status_code == 200
    assert (team_projects["bulk"][0], "viewer") in acl(db_engine, dataset)
    assert client.delete(f"/resources/{dataset}/access/projects/bulk").status_code == 200
    assert team_projects["bulk"][0] not in dict(acl(db_engine, dataset))


def role_of(db_engine, team_projects, orcid):
    with Session(db_engine) as session:
        user = session.exec(select(User).where(User.unique_id == orcid)).one()
        link = session.exec(select(UserAccessGroupLink).where(UserAccessGroupLink.user_id == user.id, UserAccessGroupLink.accessgroup_id == team_projects["films"][0])).one_or_none()
        return link.role if link else None


def test_members_grant_up_to_their_own_role(act, team_projects, db_engine):
    editor = act(EDITOR)
    assert editor.post(f"/projects/films/users/{ALICE}", params={"role": "editor"}).status_code == 200
    assert role_of(db_engine, team_projects, ALICE) == "editor"
    assert editor.post(f"/projects/films/users/{BOB}", params={"role": "admin"}).status_code == 403
    assert act(OWNER).post(f"/projects/films/users/{BOB}", params={"role": "admin"}).status_code == 200
    assert act(OWNER).post(f"/projects/films/users/{EDITOR}", params={"role": "owner"}).status_code == 409


def test_members_remove_others_up_to_their_own_role(act, team_projects, db_engine):
    act(OWNER).post(f"/projects/films/users/{ALICE}", params={"role": "admin"})
    assert act(CONTRIBUTOR).delete(f"/projects/films/users/{EDITOR}").status_code == 403
    editor = act(EDITOR)
    assert editor.delete(f"/projects/films/users/{ALICE}").status_code == 403
    assert editor.delete(f"/projects/films/users/{CONTRIBUTOR}").status_code == 200
    assert role_of(db_engine, team_projects, CONTRIBUTOR) is None
    assert act(OWNER).delete(f"/projects/films/users/{ALICE}").status_code == 200
    assert act(OWNER).delete(f"/projects/films/users/{OWNER}").status_code == 409
    assert act(EDITOR).delete(f"/projects/films/users/{EDITOR}").status_code == 200
