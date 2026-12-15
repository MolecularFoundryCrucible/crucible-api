"""The message contract: the API's RabbitMQ topology fragment and docs/asyncapi.yaml agree with
what the outbox publishes."""
import json
import re
from pathlib import Path
from unittest.mock import patch

import yaml

from app.auth.permissions import PlatformRole, Role
from app.services.workers.pipelines import routing_key
from tests.platform.test_postprocessing import as_member, datasets  # noqa: F401
from tests.files.test_storage_download_routes import DS, _file, admin  # noqa: F401
from tests.platform.test_workers import register

ROOT = Path(__file__).resolve().parents[2]
FRAGMENT = json.loads((ROOT / "rabbitmq" / "10-crucible-api.json").read_text())
ASYNCAPI = yaml.safe_load((ROOT / "docs" / "asyncapi.yaml").read_text())
TYPES = {"string": str, "integer": int, "object": dict, "null": type(None)}


def channel(address):
    [found] = [value for value in ASYNCAPI["channels"].values() if value["address"] == address]
    return found


def payload_schema(address):
    [message] = channel(address)["messages"].values()
    name = message["$ref"].rsplit("/", 1)[1]
    payload = ASYNCAPI["components"]["messages"][name]["payload"]["$ref"].rsplit("/", 1)[1]
    return ASYNCAPI["components"]["schemas"][payload]


def conforms(body, schema):
    """The subset of JSON Schema the contract uses: required keys, no unknown keys, and value types."""
    assert set(schema["required"]) <= set(body), set(schema["required"]) - set(body)
    assert set(body) <= set(schema["properties"]), set(body) - set(schema["properties"])
    for key, value in body.items():
        allowed = schema["properties"][key]["type"]
        allowed = allowed if isinstance(allowed, list) else [allowed]
        assert any(isinstance(value, TYPES[kind]) and not (kind == "integer" and isinstance(value, bool)) for kind in allowed), (key, value)


def test_the_topology_fragment_declares_only_the_api_exchanges():
    assert set(FRAGMENT) == {"exchanges"}
    assert {exchange["name"] for exchange in FRAGMENT["exchanges"]} == {"crucible.ingestion", "crucible.postprocessing"}
    for exchange in FRAGMENT["exchanges"]:
        assert (exchange["vhost"], exchange["type"], exchange["durable"], exchange["auto_delete"], exchange["internal"], exchange["arguments"]) == ("/", "topic", True, False, False, {})


def test_the_contract_lists_every_routing_key_the_api_uses():
    assert set(channel("crucible.ingestion")["x-routing-keys"]) == {"small", "medium", "large"}
    assert re.fullmatch(channel("crucible.postprocessing")["x-routing-key-pattern"], routing_key("pipeline_a"))
    for exchange in FRAGMENT["exchanges"]:
        assert channel(exchange["name"])["bindings"]["amqp"]["exchange"]["type"] == exchange["type"]


def test_published_messages_match_the_contract(client, db_engine, admin, datasets, auth_as, monkeypatch):  # noqa: F811
    from app.config import get_settings

    monkeypatch.setenv("RMQ_EXCHANGE", "crucible")
    get_settings.cache_clear()
    file_mfid = _file(db_engine, f"mf-storage-prod/{DS}/scan.pdf", generation="7")
    auth_as("ingest-worker", is_service_account=True)
    register(client, "worker-a", ["H5Ingestor"])
    auth_as("0000-0000-0000-0009", platform_role=PlatformRole.ADMIN)
    with patch("app.services.workers.outbox.send_pika_message") as send:
        client.post(f"/files/{file_mfid}/ingest", params={"ingestion_class": "H5Ingestor"})
        as_member(auth_as, Role.CONTRIBUTOR)
        client.post("/datasets/ds1/postprocess", json={"pipeline": "pipeline_a"})
    for call in send.call_args_list:
        exchange = call.kwargs["exchange"]
        keys = channel(exchange)
        assert call.kwargs["routing_key"] in keys.get("x-routing-keys", []) or re.fullmatch(keys.get("x-routing-key-pattern", "$^"), call.kwargs["routing_key"])
        assert call.kwargs["message_type"] == ASYNCAPI["components"]["messages"][next(iter(channel(exchange)["messages"].values()))["$ref"].rsplit("/", 1)[1]]["name"]
        conforms(json.loads(call.kwargs["message"]), payload_schema(exchange))
    assert [call.kwargs["exchange"] for call in send.call_args_list] == ["crucible.ingestion", "crucible.postprocessing"]
