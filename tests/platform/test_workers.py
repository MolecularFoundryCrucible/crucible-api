from datetime import timedelta
from unittest.mock import patch

import pytest

from app.services.workers import live
from app.auth.permissions import PlatformRole
from tests.files.test_storage_download_routes import DS, _file, _switch

ADMIN, OTHER_ADMIN = "0000-0000-0000-00a1", "0000-0000-0000-00a2"
OWNER, INTRUDER = "0000-0000-0000-00b1", "0000-0000-0000-00b2"
SEEDED_DEPLOYMENT = "before-4.3.0"


def register(client, worker_id, capabilities, buckets=("mf-storage-prod",), **deployment):
    entries = [entry if isinstance(entry, dict) else {"name": entry} for entry in capabilities]
    return client.put(f"/workers/{worker_id}", json={"kind": "ingestion", "capabilities": entries, "buckets": list(buckets), "worker_version": "0.4.1", "package_version": "0.2.1", **deployment})


@pytest.fixture
def admin(auth_as):
    auth_as(ADMIN, platform_role=PlatformRole.ADMIN, is_service_account=True)
    return auth_as


def test_live_workers_advertise_their_ingestors(client, admin, clock, monkeypatch):
    first = register(client, "worker-a", ["H5Ingestor", "TifIngestor"])
    assert first.status_code == 200, first.text
    assert first.json()["heartbeat_seconds"] < live.TTL.total_seconds()
    clock["value"] = timedelta(minutes=5)
    assert register(client, "worker-b", ["MrcIngestor", "H5Ingestor"]).status_code == 200
    assert client.get("/ingestors").json() == ["H5Ingestor", "MrcIngestor", "TifIngestor"]
    clock["value"] = timedelta(minutes=11)
    assert client.get("/ingestors").json() == ["H5Ingestor", "MrcIngestor"]
    listed = {w["worker_id"]: (w["live"], w["store_ids"]) for w in client.get("/workers", params={"kind": "ingestion"}).json()}
    assert listed == {"worker-a": (False, ["mf-storage-prod"]), "worker-b": (True, ["mf-storage-prod"])}
    assert [w["worker_id"] for w in client.get("/workers", params={"live": "true"}).json()] == ["worker-b"]
    assert [w["worker_id"] for w in client.get("/workers", params={"live": "false"}).json()] == ["worker-a"]
    assert client.delete("/workers/worker-b").status_code == 204
    assert client.delete("/workers/worker-b").status_code == 204
    assert client.get("/ingestors").json() == []
    assert register(client, "worker-b", ["MrcIngestor"]).status_code == 200
    _switch(monkeypatch, "INGESTION_ENABLED", "false")
    assert client.get("/ingestors").json() == []


def test_a_worker_id_belongs_to_the_account_that_registered_it_while_live(client, admin, clock):
    assert register(client, "worker-a", ["H5Ingestor"]).status_code == 200
    admin(OTHER_ADMIN, platform_role=PlatformRole.ADMIN, is_service_account=True)
    taken = register(client, "worker-a", ["TifIngestor"])
    assert (taken.status_code, taken.json()["detail"]["code"]) == (409, "worker_id_taken")
    clock["value"] = timedelta(minutes=11)
    assert register(client, "worker-a", ["TifIngestor"]).status_code == 200
    assert register(client, "worker-b", ["TifIngestor"], deployment="ingest").status_code == 200
    admin(ADMIN, platform_role=PlatformRole.ADMIN, is_service_account=True)
    taken = register(client, "worker-c", ["TifIngestor"], deployment="ingest")
    assert (taken.status_code, taken.json()["detail"]["code"]) == (409, "deployment_taken")


def test_a_deployment_and_its_workers_belong_to_the_account_that_registered_them(client, auth_as, clock):
    auth_as(OWNER, platform_role=PlatformRole.NONE, is_service_account=True)
    assert register(client, "worker-a", ["H5Ingestor"], deployment="ingest", scales_to_zero=True).status_code == 200
    clock["value"] = timedelta(minutes=11)
    auth_as(INTRUDER, platform_role=PlatformRole.NONE, is_service_account=True)
    taken = register(client, "worker-x", ["Decoy"], deployment="ingest", scales_to_zero=True)
    assert (taken.status_code, taken.json()["detail"]["code"]) == (409, "deployment_taken")
    assert client.delete("/workers/worker-a").status_code == 204
    auth_as(ADMIN, platform_role=PlatformRole.ADMIN)
    assert [w["worker_id"] for w in client.get("/workers").json()] == ["worker-a"]
    assert client.get("/ingestors").json() == ["H5Ingestor"]


@pytest.mark.parametrize("role, service_account, can_register, can_list", [
    (PlatformRole.NONE, True, True, False),
    (PlatformRole.ADMIN, False, False, True),
    (PlatformRole.SUPPORT, False, False, True),
    (PlatformRole.CONTRIBUTOR, False, False, False),
])
def test_only_service_accounts_register_and_admins_or_support_list(client, auth_as, role, service_account, can_register, can_list):
    auth_as(ADMIN, platform_role=role, is_service_account=service_account)
    assert register(client, "worker-a", ["H5Ingestor"]).status_code == (200 if can_register else 403)
    assert client.delete("/workers/worker-a").status_code == (204 if can_register else 403)
    assert client.get("/workers").status_code == (200 if can_list else 403)


def test_ingest_warns_when_no_live_worker_can_take_the_request(client, db_engine, admin, clock):
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf")
    with patch("app.services.workers.outbox.send_pika_message") as send:
        nobody = client.post(f"/files/{file_mfid}/ingest")
        unknown = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "TifIngestor"})
        register(client, "worker-a", ["H5Ingestor"], buckets=["other-bucket"])
        wrong = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "H5Ingestor"})
        register(client, "worker-b", ["TifIngestor"])
        fine = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "TifIngestor"})
    assert [response.status_code for response in (nobody, unknown, wrong, fine)] == [200, 422, 200, 200]
    assert unknown.json()["detail"] | {"message": None} == {"code": "unknown_ingestor", "ingestion_class": "TifIngestor", "message": None, "ingestors": []}
    assert send.call_count == 3
    assert [w["code"] for w in nobody.json()["warnings"]] == ["no_live_worker"]
    assert [(w["code"], w.get("bucket")) for w in wrong.json()["warnings"]] == [("store_not_read", "mf-storage-prod")]
    assert fine.json()["warnings"] == []


def test_a_deployment_stays_offered_while_its_workers_are_scaled_to_zero(client, db_engine, admin, clock):
    assert register(client, "pod-1", ["MrcIngestor"], deployment="ingest", scales_to_zero=True).status_code == 200
    assert register(client, "pod-2", ["H5Ingestor"], deployment="always-on").status_code == 200
    assert client.delete("/workers/pod-1").status_code == 204
    clock["value"] = timedelta(days=2)
    assert register(client, "pod-3", ["TifIngestor"]).status_code == 200
    assert client.get("/workers").json()[0]["worker_id"] == "pod-3"
    details = {entry["name"]: (entry["deployments"], entry["running"]) for entry in client.get("/ingestors/details").json()}
    assert details == {"H5Ingestor": (["always-on"], False), "MrcIngestor": (["ingest"], False), "TifIngestor": ([], True)}
    assert [(d["name"], d["running"], d["scales_to_zero"]) for d in client.get("/workers/deployments").json() if d["name"] != SEEDED_DEPLOYMENT] == [("always-on", 0, False), ("ingest", 0, True)]
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf")
    with patch("app.services.workers.outbox.send_pika_message"):
        idle = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "MrcIngestor"})
        stopped = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "H5Ingestor"})
    assert (idle.status_code, idle.json()["warnings"]) == (200, [])
    assert [w["code"] for w in stopped.json()["warnings"]] == ["no_live_worker"]


def test_only_a_new_or_changed_worker_replaces_what_its_deployment_declares(client, db_engine, admin, clock):
    assert register(client, "old", ["MrcIngestor", "H5Ingestor"], deployment="ingest").status_code == 200
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf")
    with patch("app.services.workers.outbox.send_pika_message"):
        waiting = client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "H5Ingestor"}).json()
    assert register(client, "new", ["MrcIngestor"], deployment="ingest").status_code == 200
    assert register(client, "old", ["MrcIngestor", "H5Ingestor"], deployment="ingest").status_code == 200
    assert register(client, "broken", [], deployment="ingest").status_code == 200
    assert [d["capabilities"] for d in client.get("/workers/deployments").json() if d["name"] != SEEDED_DEPLOYMENT] == [[{"name": "MrcIngestor", "description": None, "file_extensions": [], "parameters_schema_hash": None}]]
    assert client.get("/ingestors").json() == ["H5Ingestor", "MrcIngestor"]
    client.delete("/workers/old")
    assert client.get("/ingestors").json() == ["MrcIngestor"]
    assert client.get(f"/ingestion_requests/{waiting['id']}").json()["status"] == "requested"
    assert client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "H5Ingestor"}).status_code == 422


def test_removing_a_deployment_retires_what_nothing_else_offers(client, db_engine, admin, auth_as):
    assert register(client, "pod-a", ["MrcIngestor", "H5Ingestor"], deployment="retiring").status_code == 200
    assert register(client, "pod-b", ["MrcIngestor"], deployment="staying").status_code == 200
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf")
    with patch("app.services.workers.outbox.send_pika_message"):
        mrc, h5 = (client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": name}).json() for name in ("MrcIngestor", "H5Ingestor"))
    for pod in ("pod-a", "pod-b"):
        client.delete(f"/workers/{pod}")
    auth_as(OTHER_ADMIN, platform_role=PlatformRole.SUPPORT)
    assert client.delete("/workers/deployments/retiring").status_code == 403
    assert {c["name"] for c in client.get("/workers/deployments/retiring").json()["capabilities"]} == {"MrcIngestor", "H5Ingestor"}
    auth_as(ADMIN, platform_role=PlatformRole.ADMIN)
    removed = client.delete("/workers/deployments/retiring").json()
    assert removed == {"deployment": "retiring", "removed": True, "retired": [{"kind": "ingestion", "name": "H5Ingestor", "failed": 1}]}
    assert client.get(f"/ingestion_requests/{h5['id']}").json()["status"] == "failed"
    assert [w["code"] for w in client.get(f"/ingestion_requests/{h5['id']}").json()["warnings"]] == ["retired"]
    assert client.get(f"/ingestion_requests/{mrc['id']}").json()["status"] == "requested"
    assert client.delete("/workers/deployments/retiring").json() == {"deployment": "retiring", "removed": False, "retired": []}
    assert client.get("/workers/deployments/retiring").json()["detail"]["code"] == "unknown_deployment"


def test_ingest_warnings_are_kept_on_the_request_and_logged(client, db_engine, admin, clock, caplog):
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf")
    with patch("app.services.workers.outbox.send_pika_message", side_effect=OSError("broker down")), caplog.at_level("WARNING"):
        created = client.post(f"/files/{file_mfid}/ingest").json()
    later = client.get(f"/ingestion_requests/{created['id']}").json()
    assert [w["code"] for w in later["warnings"]] == [w["code"] for w in created["warnings"]] == ["no_live_worker", "queue_deferred"]
    assert f"ingest_warning request={created['id']} code=no_live_worker" in caplog.text


def test_ingestor_details_describe_and_suggest_by_file_name(client, admin, clock):
    assert register(client, "worker-a", [{"name": "MrcIngestor", "description": "old", "file_extensions": [".MRC"]}, "H5Ingestor"]).status_code == 200
    clock["value"] = timedelta(minutes=1)
    assert register(client, "worker-b", [{"name": "MrcIngestor", "description": "MRC maps", "file_extensions": [".mrc", ".map"]}, {"name": "TarIngestor", "file_extensions": [".tar.gz"]}]).status_code == 200
    details = {entry["name"]: (entry["description"], entry["file_extensions"]) for entry in client.get("/ingestors/details").json()}
    assert details == {"H5Ingestor": (None, []), "MrcIngestor": ("MRC maps", [".map", ".mrc"]), "TarIngestor": (None, [".tar.gz"])}
    assert [entry["name"] for entry in client.get("/ingestors/details", params={"file_name": "run/Scan.MRC"}).json()] == ["MrcIngestor"]
    assert [entry["name"] for entry in client.get("/ingestors/details", params={"file_name": "data.tar.gz"}).json()] == ["TarIngestor"]
    assert client.get("/ingestors").json() == ["H5Ingestor", "MrcIngestor", "TarIngestor"]



def test_bad_capability_metadata_is_dropped_and_reported_not_fatal(client, admin):
    response = register(client, "worker-a", [
        {"name": "MrcIngestor", "file_extensions": ["MRC", ".map", "bad ext"], "description": "x" * 2001},
        {"name": "not a name"},
        {"name": "MrcIngestor"},
        {"name": "H5Ingestor", "colour": "red"},
    ])
    assert response.status_code == 200, response.text
    assert [(c["name"], c["description"], c["file_extensions"]) for c in response.json()["capabilities"]] == [("MrcIngestor", None, [".map", ".mrc"]), ("H5Ingestor", None, [])]
    assert [(i["name"], i["field"], i["reason"]) for i in response.json()["ignored"]] == [
        ("MrcIngestor", "description", "longer than 2000 characters"),
        ("MrcIngestor", "file_extensions", "not a file extension: 'bad ext'"),
        ("not a name", "name", "not a valid ingestor name"),
        ("MrcIngestor", "name", "listed more than once"),
        ("H5Ingestor", "colour", "unknown field"),
    ]
    assert client.get("/ingestors").json() == ["H5Ingestor", "MrcIngestor"]
