import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import Session, select

from app.services.pipelines import NO_PARAMETERS, schema_hash
from app.tables import AccessGroup, Dataset, DeletionRequest, PipelineRegistration, PostprocessingRun, Resource, ResourceACL, Sample, User
from app.utils.permissions import Role

ME = "0000-0005-0000-0001"
STRANGER = "0000-0005-0000-0002"


@pytest.fixture
def datasets(db_engine):
    with Session(db_engine) as session:
        session.add(AccessGroup(id=1, group_name="proj"))
        for orcid, name in ((ME, "me"), (STRANGER, "stranger")):
            session.add(User(first_name=name, last_name=name, email=None, unique_id=orcid, username=name))
        for mfid in ("ds1", "ds2", "doomed"):
            session.add(Resource(mfid=mfid, resource_type="dataset"))
            session.add(Dataset(unique_id=mfid, dataset_name=mfid))
            session.add(ResourceACL(mfid=mfid, accessgroup_id=1, read=True, write=True, permission=Role.ADMIN.db_value))
        session.add(DeletionRequest(resource_id="doomed", resource_type="dataset", requester_id=ME, status="pending"))
        for name in PIPELINE_NAMES:
            register_pipeline(session, name)
        session.commit()
    return db_engine


PIPELINE_NAMES = ("carrier_segmentation", "insitu_aggregation", "rga_analysis", "mosaic_stitch")


def register_pipeline(session, name, schema=NO_PARAMETERS, seen=None):
    session.merge(PipelineRegistration(name=name, description=f"{name} pipeline", parameters_schema=schema, schema_hash=schema_hash(schema), last_seen_at=seen or datetime.now(timezone.utc)))


@pytest.fixture
def queue():
    with patch("app.services.outbox.send_pika_message") as send, patch("app.services.outbox.get_secret", return_value="pw"):
        yield send


def runs(engine):
    with Session(engine) as session:
        return session.exec(select(PostprocessingRun).order_by(PostprocessingRun.id)).all()


def as_member(auth_as, role, user=ME):
    auth_as(user, groups=[("proj", 1, role)])


SAMPLE_MFIDS = {
    "type": "object", "title": "Parameters",
    "properties": {"sample_mfids": {"type": "object", "additionalProperties": {"type": "string", "format": "mfid", "x-crucible-record": "sample"}}},
    "additionalProperties": False,
}
READABLE_SAMPLE, HIDDEN_SAMPLE = "06h2z0000000000000000000aa", "06h2z0000000000000000000bb"


def register_worker(client, auth_as, capabilities, worker_id="pp-1"):
    auth_as("pp-worker", is_service_account=True)
    return client.put(f"/workers/{worker_id}", json={"kind": "postprocessing", "capabilities": capabilities})


def test_pipelines_are_those_workers_registered(client, db_engine, auth_as):
    registered = register_worker(client, auth_as, [
        {"name": "insitu_aggregation", "description": "Aggregate spectra", "parameters_schema": SAMPLE_MFIDS},
        {"name": "rga_analysis", "description": "RGA", "parameters_schema": {"type": "nonsense"}, "file_extensions": [".csv"]},
        {"name": "Bad-Name"},
    ]).json()
    assert sorted((entry["name"], entry["field"]) for entry in registered["ignored"]) == [("Bad-Name", "name"), ("rga_analysis", "file_extensions"), ("rga_analysis", "parameters_schema")]
    with Session(db_engine) as session:
        register_pipeline(session, "mosaic_stitch", seen=datetime.now(timezone.utc) - timedelta(days=31))
        session.commit()
    auth_as(STRANGER, groups=[])
    pipelines = {pipeline["name"]: pipeline for pipeline in client.get("/pipelines").json()}
    assert set(pipelines) == {"insitu_aggregation", "rga_analysis"}
    assert (pipelines["insitu_aggregation"]["description"], pipelines["insitu_aggregation"]["parameters_schema"], pipelines["insitu_aggregation"]["live"]) == ("Aggregate spectra", SAMPLE_MFIDS, True)
    assert pipelines["rga_analysis"]["parameters_schema"] == NO_PARAMETERS
    assert client.post("/datasets/ds1/postprocess", json={"pipeline": "mosaic_stitch"}).json()["detail"]["code"] == "unknown_pipeline"


@pytest.fixture
def samples(datasets):
    with Session(datasets) as session:
        session.add(AccessGroup(id=2, group_name="other"))
        for mfid, group in ((READABLE_SAMPLE, 1), (HIDDEN_SAMPLE, 2)):
            session.add(Resource(mfid=mfid, resource_type="sample"))
            session.add(Sample(unique_id=mfid, sample_name=mfid))
            session.add(ResourceACL(mfid=mfid, accessgroup_id=group, read=True, write=False, permission=Role.VIEWER.db_value))
        register_pipeline(session, "insitu_aggregation", SAMPLE_MFIDS)
        session.commit()
    return datasets


@pytest.mark.parametrize("parameters, status, code", [
    ({"sample_mfids": {"run_a": READABLE_SAMPLE}}, 202, None),
    ({"sample_mfids": {"run_a": HIDDEN_SAMPLE}}, 422, "invalid_record_reference"),
    ({"sample_mfids": {"run_a": "06h2z0000000000000000000cc"}}, 422, "invalid_record_reference"),
    ({"sample_mfids": {"run_a": "not-an-mfid"}}, 422, "invalid_parameters"),
    ({"sample_mfids": {"run_a": 3}}, 422, "invalid_parameters"),
    ({"other": 1}, 422, "invalid_parameters"),
])
def test_parameters_follow_the_registered_schema(client, samples, auth_as, queue, parameters, status, code):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "insitu_aggregation", "parameters": parameters})
    assert response.status_code == status, response.text
    if code:
        assert response.json()["detail"]["code"] == code
        assert not runs(samples)
    else:
        assert (response.json()["parameters"], response.json()["parameters_schema_hash"]) == (parameters, schema_hash(SAMPLE_MFIDS))


def test_a_run_warns_when_no_live_worker_offers_the_pipeline(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    assert [w["code"] for w in client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}).json()["warnings"]] == ["no_live_worker"]
    register_worker(client, auth_as, [{"name": "rga_analysis", "description": "RGA"}])
    as_member(auth_as, Role.CONTRIBUTOR)
    assert client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}).json()["warnings"] == []


def test_contributor_queues_a_run(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "carrier_segmentation"})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["published_at"] is not None
    assert body | {"requested_at": None, "run_id": None, "published_at": None} == {
        "run_id": None, "dataset_mfid": "ds1", "pipeline": "carrier_segmentation", "parameters": {}, "status": "requested",
        "error": None, "requested_by": ME, "requested_at": None, "started_at": None, "finished_at": None, "published_at": None,
        "parameters_schema_hash": schema_hash(NO_PARAMETERS), "warnings": [{"code": "no_live_worker", "message": "No live postprocessing worker offers carrier_segmentation; the run waits in the queue until one does"}],
    }
    queue.assert_called_once()
    assert queue.call_args.kwargs["routing_key"] == "carrier-segmentation"
    assert json.loads(queue.call_args.kwargs["message"]) == {
        "run_id": body["run_id"], "dataset_mfid": "ds1", "dsid": "ds1", "pipeline": "carrier_segmentation", "parameters": {}, "requested_by": ME,
    }


def test_repeat_requests_start_new_runs(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    for _ in range(2):
        assert client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}).status_code == 202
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
    assert client.post(f"/datasets/{dataset}/postprocess", json={"pipeline": "mosaic_stitch"}).status_code == status
    queue.assert_not_called()
    assert runs(datasets) == []


@pytest.mark.parametrize("body, code", [
    ({"pipeline": "nope"}, "unknown_pipeline"),
    ({"pipeline": "mosaic_stitch", "parameters": {"tiles": 4}}, "invalid_parameters"),
])
def test_bad_requests_are_422(client, datasets, auth_as, queue, body, code):
    as_member(auth_as, Role.CONTRIBUTOR)
    response = client.post("/datasets/ds1/postprocess", json=body)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code
    queue.assert_not_called()



def test_list_and_read_runs_follow_dataset_access(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    first = client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}).json()["run_id"]
    client.post("/datasets/ds2/postprocess", json={"pipeline": "mosaic_stitch"})

    listed = client.get("/postprocessing_runs").json()
    assert listed["total"] == 2
    assert [run["dataset_mfid"] for run in listed["items"]] == ["ds2", "ds1"]
    assert [run["run_id"] for run in client.get("/postprocessing_runs", params={"dataset_mfid": "ds1"}).json()["items"]] == [first]
    assert client.get("/postprocessing_runs", params={"pipeline": "mosaic_stitch"}).json()["total"] == 1
    assert client.get(f"/postprocessing_runs/{first}").json()["pipeline"] == "rga_analysis"

    auth_as(STRANGER, groups=[])
    assert client.get("/postprocessing_runs").json()["total"] == 0
    assert client.get(f"/postprocessing_runs/{first}").status_code == 404
    assert client.get("/postprocessing_runs", params={"dataset_mfid": "ds1"}).status_code == 404


def test_status_updates(client, datasets, auth_as, queue):
    as_member(auth_as, Role.CONTRIBUTOR)
    run_id = client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}).json()["run_id"]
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
    return client.post(f"/datasets/{dataset}/postprocess", json={"pipeline": "carrier_segmentation", **body}, headers=headers)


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
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "rga_analysis"}, headers={"Idempotency-Key": "flow-1"})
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
    response = client.post("/datasets/ds1/postprocess", json={"pipeline": "carrier_segmentation"})
    assert response.status_code == 501
    assert response.json()["detail"]["code"] == "feature_disabled"
    queue.assert_not_called()
    assert runs(db_engine) == []
