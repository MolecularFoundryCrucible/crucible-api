"""Every timestamp the API returns is a UTC date-time: the OpenAPI schema declares each one as format
date-time, which UtcDatetime serializes with a Z suffix."""
import os
import re
from datetime import datetime, timezone

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.api.main import app
from app.cli import db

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


@pytest.mark.skipif(not os.getenv("CRUCIBLE_TEST_PG_URL"), reason="requires isolated test PostgreSQL")
def test_the_migration_reads_stored_text_timestamps_in_their_own_zone():
    from tests.pg_fixture import throwaway_database

    def alembic(engine, revision):
        config = Config(str(db.REPO_ROOT / "alembic.ini"))
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, revision)

    stored = ["2026-11-30T17:05:01.250000-08:00", "2026-12-01T01:05:01+00:00", "2026-12-01T01:05:01", "2026-12-01 06:35:01+05:30"]
    with throwaway_database() as engine:
        db._apply_baseline(engine)
        alembic(engine, "f7a3d9c2b815")
        with engine.begin() as connection:
            for value in stored:
                connection.execute(text("INSERT INTO ingestionrequest (time_created, status, file_to_upload, ingestion_class) VALUES (:value, 'requested', 'b/x', 'Reader')"), {"value": value})
                connection.execute(text("INSERT INTO deletionauditlog (requester_id, reviewer_id, resource_id, deleted_at) VALUES ('a', 'b', 'c', :value)"), {"value": value})
        alembic(engine, "head")
        with engine.connect() as connection:
            created = connection.execute(text("SELECT time_created FROM ingestionrequest ORDER BY id")).scalars().all()
            deleted = connection.execute(text("SELECT deleted_at FROM deletionauditlog ORDER BY id")).scalars().all()
    expected = [datetime(2026, 12, 1, 1, 5, 1, 250000, tzinfo=timezone.utc)] + [datetime(2026, 12, 1, 1, 5, 1, tzinfo=timezone.utc)] * 3
    assert created == expected and deleted == expected


@pytest.mark.skipif(not os.getenv("CRUCIBLE_TEST_PG_URL"), reason="requires isolated test PostgreSQL")
def test_the_migration_stops_on_a_timestamp_it_cannot_read():
    from tests.pg_fixture import throwaway_database

    config = Config(str(db.REPO_ROOT / "alembic.ini"))
    with throwaway_database() as engine:
        db._apply_baseline(engine)
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "f7a3d9c2b815")
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO ingestionrequest (time_created, time_completed, status, file_to_upload, ingestion_class) VALUES ('2026-12-01T01:05:01Z', 'done', 'complete', 'b/x', 'Reader')"))
        with engine.connect() as connection, pytest.raises(RuntimeError, match="ingestionrequest.time_completed': 1"):
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
