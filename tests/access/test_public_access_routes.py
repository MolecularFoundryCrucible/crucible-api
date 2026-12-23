import pytest
from sqlmodel import Session, select

from app.tables import AccessGroup, Resource, ResourceACL
from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType, PlatformRole, Role
from app.services.resources.access import is_public
from tests.locks import run_while_held
from tests.worlds import projects as people

OWNER = "0000-0000-0000-0001"
KINDS = {"datasets": {"dataset_name": "x"}, "samples": {"sample_name": "x"}}
RENAME = {"datasets": {"dataset_name": "y"}, "samples": {"sample_name": "y"}}


@pytest.fixture
def setup(client, make, act_as):
    act_as(make.person("abc", unique_id=OWNER, platform_role=PlatformRole.ADMIN))


def create(client, kind, public):
    response = client.post(f"/{kind}", json={**KINDS[kind], "public": public})
    assert response.status_code in (200, 201), response.text
    assert response.json()["public"] is public
    return response.json()["unique_id"]


def state(db_engine, mfid):
    with Session(db_engine) as session:
        grant = session.exec(select(ResourceACL).join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id).where(ResourceACL.mfid == mfid, AccessGroup.group_name == PUBLIC_GROUP_NAME)).one_or_none()
        return grant is not None


@pytest.fixture(params=sorted(KINDS))
def kind(request):
    return request.param


def test_created_public_unpublished_then_edited_stays_private(client, setup, db_engine, kind):
    mfid = create(client, kind, True)
    assert client.delete(f"/resources/{mfid}/access/public").status_code == 200
    response = client.patch(f"/{kind}/{mfid}", json=RENAME[kind])
    assert response.status_code == 200, response.text
    assert response.json()["public"] is False
    assert state(db_engine, mfid) is False


def test_published_through_the_access_route_then_edited_stays_public(client, setup, db_engine, kind):
    mfid = create(client, kind, False)
    assert client.put(f"/resources/{mfid}/access/public").status_code == 200
    response = client.patch(f"/{kind}/{mfid}", json=RENAME[kind])
    assert response.status_code == 200, response.text
    assert response.json()["public"] is True
    assert state(db_engine, mfid) is True


@pytest.mark.parametrize("value", [True, False, None])
def test_patch_refuses_public_and_changes_nothing(client, setup, db_engine, kind, value):
    mfid = create(client, kind, False)
    response = client.patch(f"/{kind}/{mfid}", json={**RENAME[kind], "public": value})
    assert response.status_code == 422
    assert "access/public" in response.text
    assert state(db_engine, mfid) is False
    assert client.get(f"/{kind}/{mfid}").json()[next(iter(KINDS[kind]))] == "x"


@pytest.mark.parametrize("public", [True, False])
def test_creation_sets_the_starting_state(client, setup, db_engine, kind, public):
    assert state(db_engine, create(client, kind, public)) is public


def test_creation_defaults_to_private(client, setup, db_engine, kind):
    response = client.post(f"/{kind}", json=KINDS[kind])
    assert response.json()["public"] is False
    assert state(db_engine, response.json()["unique_id"]) is False


def test_is_public_helper(client, setup, db_engine):
    mfid = create(client, "samples", True)
    with Session(db_engine) as session:
        assert is_public(session, mfid) is True
        assert is_public(session, "no-such-record") is False


def test_editor_cannot_publish_through_any_route(client, make, act_as, setup, db_engine, kind):
    mfid = create(client, kind, False)
    bob = make.person("bob")
    make.grant(mfid, to=make.group("editors", members=[(bob, Role.EDITOR)], group_type=AccessGroupType.CUSTOM), role=Role.EDITOR)
    act_as(bob)
    assert client.patch(f"/{kind}/{mfid}", json={"public": True}).status_code == 422
    assert client.put(f"/resources/{mfid}/access/public").status_code == 403
    assert client.patch(f"/{kind}/{mfid}", json=RENAME[kind]).status_code == 200
    assert state(db_engine, mfid) is False


@pytest.fixture
def stored_records(monkeypatch):
    from app.api.routes import resources

    written = []
    monkeypatch.setattr(resources, "write_record", lambda mfid, record, actor, operation: written.append((mfid, record["public"], record["resource_type"], actor, operation)))
    return written


def test_access_routes_keep_the_stored_record_accurate(client, setup, kind, stored_records):
    mfid = create(client, kind, False)
    assert client.put(f"/resources/{mfid}/access/public").status_code == 200
    assert client.delete(f"/resources/{mfid}/access/public").status_code == 200
    resource_type = kind[:-1]
    assert stored_records == [(mfid, True, resource_type, OWNER, "update"), (mfid, False, resource_type, OWNER, "update")]


def test_refused_publish_writes_no_stored_record(client, make, act_as, setup, kind, stored_records):
    mfid = create(client, kind, False)
    act_as(make.person("bob"))
    assert client.put(f"/resources/{mfid}/access/public").status_code in (403, 404)
    assert stored_records == []


def test_publishing_something_without_a_public_stored_value_writes_none(client, setup, db_engine, stored_records):
    with Session(db_engine) as session, session.begin():
        session.add(Resource(mfid="0tinstrument000000000000a0", resource_type="instrument"))
    client.put("/resources/0tinstrument000000000000a0/access/public")
    assert stored_records == []


@pytest.mark.parametrize("call", ["create", "edit"])
def test_public_state_is_read_once_per_write(client, setup, kind, monkeypatch, call):
    import importlib

    mfid = create(client, kind, False)
    route = importlib.import_module(f"app.api.routes.{kind}")
    calls = []
    real = route.is_public
    monkeypatch.setattr(route, "is_public", lambda session, value: calls.append(value) or real(session, value))
    response = client.post(f"/{kind}", json=KINDS[kind]) if call == "create" else client.patch(f"/{kind}/{mfid}", json=RENAME[kind])
    assert response.status_code in (200, 201), response.text
    assert len(calls) == 1
    assert response.json()["public"] is False



def test_public_filter_reads_the_public_grant(client, setup, db_engine, kind):
    public, private = create(client, kind, True), create(client, kind, False)

    def listed(value):
        response = client.get(f"/{kind}", params={"public": value})
        assert response.status_code == 200, response.text
        return {item["unique_id"] for item in response.json()["items"]}

    assert listed("true") == {public}
    assert listed("false") == {private}


@pytest.fixture
def films(act, team_projects):
    """A dataset and a sample in one project, and the MFID of another one."""
    client = act(people.OWNER)
    made = {kind: client.post(f"/{kind}", json={**body, "project_mfid": team_projects["films"][1]}).json()["unique_id"] for kind, body in KINDS.items()}
    return {"bulk": team_projects["bulk"][1], **made}


def test_a_move_updates_the_stored_record(act, films, kind, monkeypatch):
    from app.api.routes import resources

    written = []
    monkeypatch.setattr(resources, "write_record", lambda mfid, record, actor, operation: written.append((mfid, record["project_mfid"], operation)))
    response = act(people.OWNER).post(f"/resources/{films[kind]}/project", params={"confirm": True}, json={"project_mfid": films["bulk"]})
    assert response.status_code == 200, response.text
    assert written == [(films[kind], films["bulk"], "update")]


def test_the_second_of_two_simultaneous_moves_sees_the_first(act, films, team_projects, make, team, db_engine):
    third = make.project("third", owner=team[people.OWNER]).unique_id
    owner, mfid = act(people.OWNER), films["datasets"]
    groups = {"dataset": mfid, "old": team_projects["films"][0], "new": team_projects["bulk"][0], "project": films["bulk"]}
    response = run_while_held(db_engine, [
        ("UPDATE dataset SET project_mfid = :project WHERE unique_id = :dataset", groups),
        ("UPDATE resourceacl SET accessgroup_id = :new WHERE mfid = :dataset AND accessgroup_id = :old", groups),
    ], lambda: owner.post(f"/resources/{mfid}/project", params={"confirm": True}, json={"project_mfid": third}))
    assert response.status_code == 200, response.text
    held = {g["principal_id"] for g in owner.get(f"/resources/{mfid}/access").json() if g["principal_type"] == "project"}
    assert held == {third}


def test_sharing_with_a_project_waits_for_a_move_into_it(act, films, team_projects, db_engine):
    owner, mfid = act(people.OWNER), films["datasets"]
    response = run_while_held(db_engine, [("UPDATE dataset SET project_mfid = :project WHERE unique_id = :dataset", {"dataset": mfid, "project": films["bulk"]})],
                              lambda: owner.put(f"/resources/{mfid}/access/projects/{films['bulk']}", json={"permission": "viewer"}))
    assert response.status_code == 409, response.text
    assert [g["permission"] for g in owner.get(f"/resources/{mfid}/access").json() if g["principal_type"] == "project"] == ["admin"]


def test_the_second_of_two_simultaneous_publications_succeeds(act, films, db_engine):
    owner, mfid = act(people.OWNER), films["datasets"]
    response = run_while_held(db_engine, [
        ("SELECT 1 FROM idtype WHERE mfid = :mfid FOR NO KEY UPDATE", {"mfid": mfid}),
        ("INSERT INTO resourceacl (mfid, accessgroup_id, permission) SELECT :mfid, id, 'viewer' FROM accessgroup WHERE group_name = 'public'", {"mfid": mfid}),
    ], lambda: owner.put(f"/resources/{mfid}/access/public"))
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("action", ["delete", "approve", "move", "transfer", "instrument"])
def test_writes_lock_the_dataset_before_its_resource_row(act, films, make, team, db_engine, action):
    owner, mfid = act(people.OWNER), films["datasets"]
    if action == "approve":
        request_id = owner.post(f"/resources/{mfid}/delete").json()["id"]
    send = {
        "delete": lambda: owner.delete(f"/resources/{mfid}", params={"force": True}),
        "approve": lambda: owner.patch(f"/deletion_requests/{request_id}", params={"status": "approved"}),
        "move": lambda: owner.post(f"/resources/{mfid}/project", params={"confirm": True}, json={"project_mfid": films["bulk"]}),
        "transfer": lambda: owner.post(f"/resources/{mfid}/transfer_ownership", params={"confirm": True}, json={"new_owner": people.EDITOR}),
        "instrument": lambda instrument=make.instrument("scope", owner=team[people.OWNER]).unique_id: owner.put(f"/datasets/{mfid}/instrument", json={"instrument_mfid": instrument}),
    }[action]
    response = run_while_held(db_engine, [("SELECT 1 FROM dataset WHERE unique_id = :mfid FOR UPDATE", {"mfid": mfid})], send,
                              free=("SELECT 1 FROM idtype WHERE mfid = :mfid FOR UPDATE", {"mfid": mfid}))
    assert response.status_code == 200, response.text
