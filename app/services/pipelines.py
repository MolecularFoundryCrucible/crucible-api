import hashlib
import json
from datetime import timedelta
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict

from app.general_utils import is_valid_mfid


class NoParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")


PIPELINE_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,62}$"
# A pipeline no worker has registered for this long is no longer offered.
RETAIN = timedelta(days=30)


def routing_key(pipeline: str) -> str:
    return pipeline.replace("_", "-")


# A pipeline whose worker sends no parameters_schema takes none.
NO_PARAMETERS = NoParameters.model_json_schema()
MAX_SCHEMA_BYTES = 64 * 1024
RECORD_KEY = "x-crucible-record"
RECORD_TYPES = ("dataset", "sample")
MAX_DEPTH = 64

FORMATS = FormatChecker()


@FORMATS.checks("mfid")
def _mfid_format(value) -> bool:
    return not isinstance(value, str) or is_valid_mfid(value)


def canonical(schema: dict[str, Any]) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


def schema_hash(schema: dict[str, Any]) -> str:
    return hashlib.sha256(canonical(schema).encode()).hexdigest()


def _objects(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("nested too deeply")
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item, depth + 1)


def schema_problem(schema) -> str | None:
    """Why a worker's parameters_schema cannot be used, or None."""
    if not isinstance(schema, dict):
        return "not an object"
    if len(canonical(schema).encode()) > MAX_SCHEMA_BYTES:
        return f"larger than {MAX_SCHEMA_BYTES // 1024} KB"
    try:
        Draft202012Validator.check_schema(schema)
        for node in _objects(schema):
            reference = node.get("$ref")
            if isinstance(reference, str) and not reference.startswith("#"):
                return f"refers outside the schema: {reference}"
            if RECORD_KEY in node and node[RECORD_KEY] not in RECORD_TYPES:
                return f"{RECORD_KEY} must be one of {', '.join(RECORD_TYPES)}"
    except SchemaError as error:
        return f"not a valid JSON Schema: {error.message}"
    except ValueError as error:
        return str(error)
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
        for _ in range(MAX_DEPTH):
            reference = node.get("$ref") if isinstance(node, dict) else None
            if not (isinstance(reference, str) and reference.startswith("#")):
                return node
            target = schema
            for part in filter(None, reference[1:].split("/")):
                target = target.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(target, dict) else {}
            node = {**target, **{key: value for key, value in node.items() if key != "$ref"}}
        return node

    def walk(node, value, path, depth):
        node = resolve(node)
        if depth > MAX_DEPTH or not isinstance(node, dict):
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
