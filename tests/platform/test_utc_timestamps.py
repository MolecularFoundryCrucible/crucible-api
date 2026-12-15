"""Every timestamp the API returns is a UTC date-time: the OpenAPI schema declares each one as format
date-time, which UtcDatetime serializes with a Z suffix."""
import re

from app.api.main import app

TIMESTAMP_NAME = re.compile(r"(^time_|_time$|_at$|^timestamp$)")
# Producer-supplied scientific metadata, stored and returned as given (docs/timestamps.md).
NOT_DATE_TIMES = {("DatasetResponse", "timestamp"), ("DatasetRead", "timestamp"), ("DatasetCreate", "timestamp"),
                  ("DatasetUpdate", "timestamp"), ("SampleResponse", "timestamp"), ("SampleRead", "timestamp"),
                  ("SampleCreate", "timestamp"), ("SampleUpdate", "timestamp")}


def _is_date_time(schema):
    options = schema.get("anyOf", [schema])
    return any(option.get("format") == "date-time" for option in options)


def test_every_timestamp_in_the_schema_is_a_date_time():
    schemas = app.openapi()["components"]["schemas"]
    offenders = sorted(
        f"{model}.{name}"
        for model, schema in schemas.items()
        for name, prop in schema.get("properties", {}).items()
        if TIMESTAMP_NAME.search(name) and (model, name) not in NOT_DATE_TIMES and not model.endswith("Query") and not _is_date_time(prop)
    )
    assert offenders == []
