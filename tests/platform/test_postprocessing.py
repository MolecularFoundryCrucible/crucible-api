import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import Session, select

from app.services.workers.pipelines import NO_PARAMETERS, schema_hash
from app.services.workers.retirement import RETIRED_RUN, retire_capability
from app.tables import AccessGroup, Dataset, DeletionRequest, PipelineRegistration, PostprocessingRun, Resource, ResourceACL, Sample, User, WorkerDeployment
from app.auth.permissions import PlatformRole, Role
from tests.platform.test_workers import clock  # noqa: F401

ME = "0000-0005-0000-0001"
STRANGER = "0000-0005-0000-0002"


@pytest.fixture
def datasets(db_engine):
    with Session(db_engine) as session:
        proj = AccessGroup(group_name="proj")
        session.add(proj)
        session.flush()
        for orcid, name in ((ME, "me"), (STRANGER, "stranger")):
            session.add(User(first_name=name, last_name=name, email=None, unique_id=orcid, username=name))
        for mfid in ("ds1", "ds2", "doomed"):
            session.add(Resource(mfid=mfid, resource_type="dataset"))
            session.add(Dataset(unique_id=mfid, dataset_name=mfid))
            session.add(ResourceACL(mfid=mfid, accessgroup_id=proj.id, read=True, write=True, permission=Role.ADMIN.db_value))
        session.add(DeletionRequest(resource_id="doomed", resource_type="dataset", requester_id=ME, status="pending"))
        for name in PIPELINE_NAMES:
            register_pipeline(session, name)
        session.commit()
    return db_engine


PIPELINE_NAMES = ("pipeline_a", "pipeline_c", "pipeline_b", "pipeline_d")


def register_pipeline(session, name, schema=NO_PARAMETERS):
    """Declared by a deployment whose workers are not running."""
    now = datetime.now(timezone.utc)
    session.merge(PipelineRegistration(name=name, description=f"{name} pipeline", parameters_schema=schema, schema_hash=schema_hash(schema), last_seen_at=now))
    session.flush()
    deployment = session.get(WorkerDeployment, "pp-deploy") or WorkerDeployment(name="pp-deploy", kind="postprocessing", registered_by="pp-worker", declared_at=now, last_seen_at=now)
    deployment.capabilities = [*(c for c in deployment.capabilities if c["name"] != name), {"name": name, "parameters_schema_hash": schema_hash(schema)}]
    session.add(deployment)
    session.flush()


@pytest.fixture
def queue():
    with patch("app.services.workers.outbox.send_pika_message") as send, patch("app.services.workers.outbox.get_secret", return_value="pw"):
        yield send


def runs(engine):
    with Session(engine) as session:
        return session.exec(select(PostprocessingRun).order_by(PostprocessingRun.id)).all()


def as_member(auth_as, role, user=ME):
    from app.api.dependencies import get_engine

    with Session(get_engine()) as session:
        proj = session.exec(select(AccessGroup).where(AccessGroup.group_name == "proj")).one()
    auth_as(user, groups=[("proj", proj.id, role)])


SAMPLE_MAP = {
    "type": "object", "title": "Parameters",
    "properties": {"samples": {"type": "object", "additionalProperties": {"type": "string", "format": "mfid", "x-crucible-record": "sample"}}},
    "additionalProperties": False,
}
READABLE_SAMPLE, HIDDEN_SAMPLE = "06h2z0000000000000000000aa", "06h2z0000000000000000000bb"


def register_worker(client, auth_as, capabilities, worker_id="pp-1"):
    auth_as("pp-worker", is_service_account=True, platform_role=PlatformRole.ADMIN)
    return client.put(f"/workers/{worker_id}", json={"kind": "postprocessing", "capabilities": capabilities})


def test_pipelines_are_those_workers_registered(client, datasets, db_engine, auth_as):
    registered = register_worker(client, auth_as, [
        {"name": "pipeline_c", "description": "Pipeline C", "parameters_schema": SAMPLE_MAP},
        {"name": "pipeline_b", "description": "Pipeline B", "parameters_schema": {"type": "nonsense"}, "file_extensions": [".csv"]},
        {"name": "Bad-Name"},
    ]).json()
    assert sorted((entry["name"], entry["field"]) for entry in registered["ignored"]) == [("Bad-Name", "name"), ("pipeline_b", "file_extensions"), ("pipeline_b", "parameters_schema")]
    auth_as(STRANGER, groups=[])
    pipelines = {pipeline["name"]: pipeline for pipeline in client.get("/pipelines").json() if pipeline["name"] in PIPELINE_NAMES}
    assert {name: (pipeline["running"], pipeline["deployments"]) for name, pipeline in pipelines.items()} == {
        "pipeline_a": (False, ["pp-deploy"]), "pipeline_b": (True, ["pp-deploy"]), "pipeline_c": (True, ["pp-deploy"]), "pipeline_d": (False, ["pp-deploy"])}
    assert (pipelines["pipeline_c"]["description"], pipelines["pipeline_c"]["parameters_schema"]) == ("Pipeline C", SAMPLE_MAP)
    assert pipelines["pipeline_b"]["parameters_schema"] == NO_PARAMETERS
    as_member(auth_as, Role.CONTRIBUTOR)
    assert client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_x"}).json()["detail"]["code"] == "unknown_pipeline"


@pytest.fixture
def samples(datasets):
    with Session(datasets) as session:
        other = AccessGroup(group_name="other")
        session.add(other)
        proj = session.exec(select(AccessGroup).where(AccessGroup.group_name == "proj")).one()
        session.flush()
        for mfid, group in ((READABLE_SAMPLE, proj.id), (HIDDEN_SAMPLE, other.id)):
            session.add(Resource(mfid=mfid, resource_type="sample"))
            session.add(Sample(unique_id=mfid, sample_name=mfid))
            session.add(ResourceACL(mfid=mfid, accessgroup_id=group, read=True, write=False, permission=Role.VIEWER.db_value))
        register_pipeline(session, "pipeline_c", SAMPLE_MAP)
        session.commit()
    return datasets


@pytest.mark.parametrize("parameters, status, code", [
    ({"samples": {"run_a": READABLE_SAMPLE}}, 202, None),
    ({"samples": {"run_a": HIDDEN_SAMPLE}}, 422, "invalid_record_reference"),
    ({"samples": {"run_a": "06h2z0000000000000000000cc"}}, 422, "invalid_record_reference"),
    ({"samples": {"run_a": "not-an-mfid"}}, 422, "invalid_parameters"),
    ({"samples": {"run_a": 3}}, 422, "invalid_parameters"),
    ({"other": 1}, 422, "invalid_parameters"),
])
def test_parameters_follow_the_registered_schema(client, samples, auth_as, queue, parameters, status, code):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_c", "parameters": parameters})
    assert response.status_code == status, response.text
    if code:
        assert response.json()["detail"]["code"] == code
        assert not runs(samples)
    else:
        assert (response.json()["parameters"], response.json()["parameters_schema_hash"]) == (parameters, schema_hash(SAMPLE_MAP))


def test_only_admin_service_accounts_register_postprocessing_workers(client, auth_as):
    auth_as("pp-worker", is_service_account=True)
    assert client.put("/workers/pp-1", json={"kind": "postprocessing", "capabilities": [{"name": "pipeline_b"}]}).status_code == 403


def nested(levels, leaf):
    return leaf if levels == 0 else {"type": "object", "properties": {"a": nested(levels - 1, leaf)}}


@pytest.mark.parametrize("schema, reason", [
    ({"type": "object", "patternProperties": {"^g": {"type": "string", "x-crucible-record": "sample"}}}, "patternProperties"),
    ({"type": "object", "properties": {"s": {"x-crucible-record": "sample"}}}, "on a string"),
    ({"$defs": {"N": {"type": "object", "properties": {"child": {"anyOf": [{"$ref": "#/$defs/N"}, {"type": "null"}]}}}}, "$ref": "#/$defs/N"}, "recursive"),
    ({"$ref": "#"}, "$defs"),
    ({"type": "string", "pattern": "^(a+)+$"}, "pattern"),
    ({"$defs": {"A": nested(20, {"$ref": "#/$defs/B"}), "B": nested(20, {"type": "string"})}, "$ref": "#/$defs/A"}, "once $ref is followed"),
    ({"type": "object", "anyOf": {"type": "string"}}, "not a valid JSON Schema"),
])
def test_schemas_the_record_check_cannot_follow_are_refused(client, auth_as, schema, reason):
    ignored = register_worker(client, auth_as, [{"name": "pipeline_b", "parameters_schema": schema}]).json()["ignored"]
    assert ignored[0]["field"] == "parameters_schema" and reason in ignored[0]["reason"]


def test_the_latest_schema_declared_wins_and_old_workers_heartbeats_do_not_switch_it_back(client, db_engine, auth_as, clock):
    register_worker(client, auth_as, [{"name": "pipeline_c"}], worker_id="old")
    register_worker(client, auth_as, [{"name": "pipeline_c", "parameters_schema": SAMPLE_MAP}], worker_id="new")
    clock["value"] = timedelta(minutes=2)
    register_worker(client, auth_as, [{"name": "pipeline_c"}], worker_id="old")
    with Session(db_engine) as session:
        assert session.get(PipelineRegistration, "pipeline_c").parameters_schema == SAMPLE_MAP


def test_retiring_a_pipeline_fails_its_waiting_runs(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    waiting = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_a"}).json()
    assert [item.model_dump() for item in retire_capability(datasets, "postprocessing", "pipeline_a")] == [{"kind": "postprocessing", "name": "pipeline_a", "failed": 1}]
    assert (runs(datasets)[0].status, runs(datasets)[0].error) == ("failed", RETIRED_RUN)
    assert waiting["run_id"] == runs(datasets)[0].id
    assert "pipeline_a" not in [pipeline["name"] for pipeline in client.get("/pipelines").json()]


def test_a_run_warns_when_no_live_worker_offers_the_pipeline(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    assert [w["code"] for w in client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}).json()["warnings"]] == ["no_live_worker"]
    register_worker(client, auth_as, [{"name": "pipeline_b", "description": "Pipeline B"}])
    as_member(auth_as, Role.CONTRIBUTOR)
    assert client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}).json()["warnings"] == []


def test_contributor_queues_a_run(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_a"})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["published_at"] is not None
    assert body | {"requested_at": None, "run_id": None, "published_at": None} == {
        "run_id": None, "dataset_mfid": "ds1", "pipeline": "pipeline_a", "parameters": {}, "status": "requested",
        "error": None, "requested_by": ME, "requested_at": None, "started_at": None, "finished_at": None, "published_at": None,
        "parameters_schema_hash": schema_hash(NO_PARAMETERS), "warnings": [{"code": "no_live_worker", "message": "No postprocessing worker offering pipeline_a is running; the run is queued and starts when one does"}],
    }
    queue.assert_called_once()
    assert queue.call_args.kwargs["routing_key"] == "pipeline-a"
    assert json.loads(queue.call_args.kwargs["message"]) == {
        "run_id": body["run_id"], "dataset_mfid": "ds1", "dsid": "ds1", "pipeline": "pipeline_a", "parameters": {}, "requested_by": ME,
    }


def test_repeat_requests_start_new_runs(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    for _ in range(2):
        assert client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}).status_code == 202
    assert len(runs(datasets)) == 2


@pytest.mark.parametrize("dataset, role, user, status", [
    ("ds1", Role.VIEWER, ME, 403),
    ("ds1", None, STRANGER, 404),
    ("missing", Role.OWNER, ME, 404),
    ("doomed", Role.OWNER, ME, 409),
])
def test_refused_requests_queue_nothing(client, datasets, auth_as, queue, dataset, role, user, status):
    if role is None:
        auth_as(user, groups=[])
    else:
        as_member(auth_as, role, user)
    assert client.post(f"/datasets/{dataset}/postprocess", json={"pipeline": "pipeline_d"}).status_code == status
    queue.assert_not_called()
    assert runs(datasets) == []


@pytest.mark.parametrize("body, code", [
    ({"pipeline": "nope"}, "unknown_pipeline"),
    ({"pipeline": "pipeline_d", "parameters": {"tiles": 4}}, "invalid_parameters"),
])
def test_bad_requests_are_422(client, datasets, auth_as, queue, body, code):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    queue.assert_not_called()



def test_list_and_read_runs_follow_dataset_access(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    first = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}).json()["run_id"]
    client.post("/datasets/ds2/postprocess", json={"pipeline": "pipeline_d"})

    listed = client.get("/postprocessing_runs").json()
    assert listed["total"] == 2
    assert [run["dataset_mfid"] for run in listed["items"]] == ["ds2", "ds1"]
    assert [run["run_id"] for run in client.get("/postprocessing_runs", params={"dataset_mfid": "ds1"}).json()["items"]] == [first]
    assert client.get("/postprocessing_runs", params={"pipeline": "pipeline_d"}).json()["total"] == 1
    assert client.get(f"/postprocessing_runs/{first}").json()["pipeline"] == "pipeline_b"

    auth_as(STRANGER, groups=[])
    assert client.get("/postprocessing_runs").json()["total"] == 0
    assert client.get(f"/postprocessing_runs/{first}").status_code == 404
    assert client.get("/postprocessing_runs", params={"dataset_mfid": "ds1"}).status_code == 404


def test_status_updates(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    run_id = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}).json()["run_id"]
    assert client.patch(f"/postprocessing_runs/{run_id}", json={"status": "running"}).status_code == 403

    as_member(auth_as, Role.EDITOR)
    running = client.patch(f"/postprocessing_runs/{run_id}", json={"status": "running"}).json()
    assert running["status"] == "running" and running["started_at"] is not None and running["finished_at"] is None
    failed = client.patch(f"/postprocessing_runs/{run_id}", json={"status": "failed", "error": "no RGA channels"}).json()
    assert (failed["status"], failed["error"], failed["started_at"]) == ("failed", "no RGA channels", running["started_at"])
    assert failed["finished_at"] is not None

    again = client.patch(f"/postprocessing_runs/{run_id}", json={"status": "completed"})
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "run_finished"
    assert client.patch(f"/postprocessing_runs/{run_id}", json={"status": "requested"}).status_code == 422


def postprocess(client, key=None, dataset="ds1", **body):
    headers = {"Idempotency-Key": key} if key else {}
    return client.post(f"/datasets/{dataset}/postprocess", json={"pipeline": "pipeline_a", **body}, headers=headers)


def test_retries_with_the_same_key_return_the_original_run(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    first = postprocess(client, "flow-1")
    again = postprocess(client, "flow-1")
    assert (first.status_code, again.status_code) == (202, 202)
    assert again.json()["run_id"] == first.json()["run_id"]
    assert queue.call_count == 1
    assert len(runs(datasets)) == 1


def test_a_reused_key_with_a_different_request_is_409(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    run_id = postprocess(client, "flow-1").json()["run_id"]
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_b"}, headers={"Idempotency-Key": "flow-1"})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "idempotency_key_reused"
    assert response.json()["detail"]["run_id"] == run_id


def test_keys_are_scoped_to_caller_and_dataset(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    postprocess(client, "flow-1")
    postprocess(client, "flow-1", dataset="ds2")
    as_member(auth_as, Role.CONTRIBUTOR, user=STRANGER)
    postprocess(client, "flow-1")
    postprocess(client)
    postprocess(client)
    assert len(runs(datasets)) == 5


def test_a_retry_after_a_queue_failure_sends_the_same_run(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    queue.side_effect = ConnectionError("broker down")
    deferred = postprocess(client, "flow-1")
    assert (deferred.status_code, deferred.json()["published_at"]) == (202, None)
    queue.side_effect = None
    retried = postprocess(client, "flow-1")
    assert retried.status_code == 202
    body = retried.json()
    assert (body["run_id"], body["status"], body["published_at"] is not None) == (deferred.json()["run_id"], "requested", True)
    assert len(runs(datasets)) == 1


def test_a_retry_does_not_bypass_access_checks(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    postprocess(client, "flow-1")
    as_member(auth_as, Role.VIEWER)
    assert postprocess(client, "flow-1").status_code == 403


def test_postprocess_disabled_creates_no_run(client, datasets, auth_as, queue, db_engine, monkeypatch):
    from app.config import get_settings

    as_member(auth_as, Role.CONTRIBUTOR)
    monkeypatch.setenv("INGESTION_ENABLED", "false")
    get_settings.cache_clear()
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_a"})
    assert response.status_code == 501
    assert response.json()["detail"]["code"] == "feature_disabled"
    queue.assert_not_called()
    assert runs(db_engine) == []
