import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, select

from app.auth.common import as_utc
from app.utils.general import is_valid_mfid
from app.services.workers import live
from app.tables import PipelineRegistration


class NoParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")


PIPELINE_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
# A pipeline no worker has registered for this long is no longer offered.
PIPELINE_RETAIN = timedelta(days=30)
# A pipeline whose worker sends no parameters_schema takes none.
NO_PARAMETERS = NoParameters.model_json_schema()
MAX_SCHEMA_BYTES = 64 * 1024
# Deepest a schema may nest, counted through every $ref.
MAX_SCHEMA_NESTING = 32
# The record check stops here; schemas are refused well before it (MAX_SCHEMA_NESTING).
MAX_PARAMETER_DEPTH = 128
RECORD_KEY = "x-crucible-record"
RECORD_TYPES = ("dataset", "sample")
# What pydantic emits for parameter models, less what the record check cannot follow (patternProperties,
# if/then/else, contains, dependent and unevaluated keywords, anchors, nested $id, $dynamicRef) and pattern,
# which Python's re matches without a time limit.
KEYWORDS = {
    "$schema", "$defs", "$ref", "$comment", "title", "description", "default", "examples", "deprecated", "readOnly", "writeOnly",
    "type", "enum", "const", "format", "properties", "additionalProperties", "required", "minProperties", "maxProperties",
    "items", "prefixItems", "minItems", "maxItems", "uniqueItems", "anyOf", "oneOf", "allOf", "discriminator",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
}
MAP_KEYWORDS = ("properties", "$defs")
ONE_KEYWORDS = ("additionalProperties", "items")
LIST_KEYWORDS = ("prefixItems", "anyOf", "oneOf", "allOf")
FORMATS = FormatChecker()


def routing_key(pipeline: str) -> str:
    return pipeline.replace("_", "-")


def canonical(schema: dict[str, Any]) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


def schema_hash(schema: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(schema).encode()).hexdigest()


def schema_problem(schema) -> str | None:
    """Why a worker's parameters_schema cannot be used, or None. Only what the record check can follow is
    accepted, so every x-crucible-record a request can reach is checked."""
    if not isinstance(schema, dict):
        return "not an object"
    try:
        if len(canonical(schema).encode()) > MAX_SCHEMA_BYTES:
            return f"larger than {MAX_SCHEMA_BYTES // 1024} KB"
        Draft202012Validator.check_schema(schema)
        problem = _structure_problem(schema)
        if problem:
            return problem
        parameter_errors(schema, {})
    except SchemaError as error:
        return f"not a valid JSON Schema: {error.message}"
    except Exception as error:
        return f"cannot be applied: {type(error).__name__}"
    return None


def parameter_errors(schema: dict[str, Any], parameters: dict[str, Any]) -> list[dict[str, Any]]:
    validator = Draft202012Validator(schema, format_checker=FORMATS)
    errors = sorted(validator.iter_errors(parameters), key=lambda error: [str(part) for part in error.absolute_path])
    return [{"path": list(error.absolute_path), "message": error.message} for error in errors]


def record_references(schema: dict[str, Any], parameters: dict[str, Any]) -> list[tuple[list, str, str]]:
    """The (path, record type, value) of every parameter the schema marks with x-crucible-record, following
    properties, additionalProperties, items, prefixItems, anyOf, oneOf, allOf and local $ref."""
    found = {}

    def resolve(node):
        for _ in range(MAX_PARAMETER_DEPTH):
            reference = node.get("$ref") if isinstance(node, dict) else None
            if not (isinstance(reference, str) and reference.startswith("#")):
                return node
            target = schema
            for part in filter(None, reference[1:].split("/")):
                target = target.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(target, dict) else {}
            node = {**target, **{key: value for key, value in node.items() if key != "$ref"}}
        return node

    def walk(node, value, path, depth):
        if depth > MAX_PARAMETER_DEPTH:
            raise ValueError("parameters nested too deeply")
        node = resolve(node)
        if not isinstance(node, dict):
            return
        if node.get(RECORD_KEY) in RECORD_TYPES and isinstance(value, str):
            found[tuple(map(str, path))] = (path, node[RECORD_KEY], value)
        for keyword in ("anyOf", "oneOf", "allOf"):
            for branch in node.get(keyword) or []:
                walk(branch, value, path, depth + 1)
        if isinstance(value, dict):
            properties, extra = node.get("properties") or {}, node.get("additionalProperties")
            for key, item in value.items():
                if key in properties:
                    walk(properties[key], item, [*path, key], depth + 1)
                elif isinstance(extra, dict):
                    walk(extra, item, [*path, key], depth + 1)
        elif isinstance(value, list):
            prefix, items = node.get("prefixItems") or [], node.get("items")
            for index, item in enumerate(value):
                walk(prefix[index] if index < len(prefix) else items, item, [*path, index], depth + 1)

    walk(schema, parameters, [], 0)
    return list(found.values())


def record_pipelines(session: Session, worker_id: str, kept, schemas: dict[str, dict], current: datetime) -> None:
    """Keep each pipeline as registered. A new schema replaces the stored one only once no other live worker
    still offers the stored one, so a rollout switches once, when the last old worker is gone. An invalid
    schema or a missing description leaves the stored one in place. Rows are taken in name order, so
    concurrent registrations lock them in the same order."""
    for capability in sorted(kept, key=lambda capability: capability.name):
        row = session.exec(select(PipelineRegistration).where(PipelineRegistration.name == capability.name).with_for_update()).one_or_none()
        if row is None:
            schema = schemas.get(capability.name, NO_PARAMETERS)
            row = PipelineRegistration(name=capability.name, parameters_schema=schema, schema_hash=schema_hash(schema), last_seen_at=current)
        elif capability.parameters_schema_hash not in (None, row.schema_hash) and not _offered_by_others(session, worker_id, row.name, row.schema_hash):
            row.parameters_schema, row.schema_hash = schemas[capability.name], capability.parameters_schema_hash
        if capability.description is not None:
            row.description = capability.description
        row.last_seen_at = current
        session.add(row)


def list_pipelines(session: Session) -> list[PipelineRegistration]:
    """The pipelines a worker registered within PIPELINE_RETAIN of now, by name."""
    return list(session.exec(select(PipelineRegistration).where(PipelineRegistration.last_seen_at > live.now() - PIPELINE_RETAIN).order_by(PipelineRegistration.name)).all())


def get_pipeline(session: Session, name: str) -> PipelineRegistration | None:
    row = session.get(PipelineRegistration, name)
    return row if row is not None and as_utc(row.last_seen_at) > live.now() - PIPELINE_RETAIN else None


def live_pipelines(session: Session) -> set[str]:
    return set(live.capabilities(session, "postprocessing"))


@FORMATS.checks("mfid")
def _mfid_format(value) -> bool:
    return not isinstance(value, str) or is_valid_mfid(value)


def _definition(reference: str) -> str | None:
    prefix = "#/$defs/"
    name = reference[len(prefix):] if reference.startswith(prefix) else None
    return name if name and "/" not in name and "~" not in name else None


class _Refused(Exception):
    pass


def _structure_problem(schema: dict) -> str | None:
    """Nesting counts across $ref: a definition's depth adds to the depth of every place that uses it."""
    definitions = schema.get("$defs") if isinstance(schema.get("$defs"), dict) else {}
    deepest, uses = {}, {}
    stack = [(schema, 0, None)]
    while stack:
        node, depth, owner = stack.pop()
        if depth > MAX_SCHEMA_NESTING:
            return f"nested deeper than {MAX_SCHEMA_NESTING} levels"
        deepest[owner] = max(deepest.get(owner, 0), depth)
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict):
            return "a subschema is not an object"
        unknown = sorted(key for key in node if key not in KEYWORDS and not key.startswith("x-"))
        if unknown:
            return f"uses keywords the API does not support: {', '.join(unknown)}"
        if "$ref" in node:
            target = _definition(node["$ref"]) if isinstance(node["$ref"], str) else None
            if target is None or target not in definitions:
                return f"$ref must name an entry of $defs: {node['$ref']!r}"
            uses.setdefault(owner, []).append((depth, target))
        if RECORD_KEY in node and (node[RECORD_KEY] not in RECORD_TYPES or node.get("type") != "string"):
            return f"{RECORD_KEY} must be one of {', '.join(RECORD_TYPES)}, on a string"
        for keyword in MAP_KEYWORDS:
            if isinstance(node.get(keyword), dict):
                for key, child in node[keyword].items():
                    stack.append((child, 0, key) if keyword == "$defs" and node is schema else (child, depth + 1, owner))
        for keyword in ONE_KEYWORDS:
            if isinstance(node.get(keyword), (dict, bool)):
                stack.append((node[keyword], depth + 1, owner))
        for keyword in LIST_KEYWORDS:
            for child in node.get(keyword) or []:
                stack.append((child, depth + 1, owner))
    nesting, visiting = {}, set()

    def nested(name, above):
        if name in nesting:
            return nesting[name]
        if name in visiting:
            raise _Refused("recursive schemas are not supported")
        if above > MAX_SCHEMA_NESTING:
            raise _Refused(f"nested deeper than {MAX_SCHEMA_NESTING} levels once $ref is followed")
        visiting.add(name)
        found = max([deepest.get(name, 0), *(depth + 1 + nested(target, above + depth + 1) for depth, target in uses.get(name, ()))])
        visiting.discard(name)
        nesting[name] = found
        return found

    try:
        if max(nested(name, 0) for name in [None, *definitions]) > MAX_SCHEMA_NESTING:
            return f"nested deeper than {MAX_SCHEMA_NESTING} levels once $ref is followed"
    except _Refused as refused:
        return str(refused)
    return None


def _offered_by_others(session: Session, worker_id: str, name: str, digest: str) -> bool:
    return any(
        capability["name"] == name and capability.get("parameters_schema_hash") == digest
        for row in live.live_rows(session, "postprocessing") if row.worker_id != worker_id
        for capability in row.capabilities
    )
