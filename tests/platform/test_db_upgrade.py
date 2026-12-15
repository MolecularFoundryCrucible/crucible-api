from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.cli import db
from tests.pg_fixture import throwaway_database

HEAD = ScriptDirectory(str(db.REPO_ROOT / "migrations")).get_current_head()


@pytest.fixture
def empty_db():
    with throwaway_database() as engine:
        yield engine


def _tables(engine):
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names(schema="public"))


def test_empty_database_is_initialized_to_head(empty_db):
    assert db.upgrade_database(empty_db) == "initialized"
    with empty_db.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [HEAD]
        assert connection.execute(text("SELECT group_type FROM accessgroup WHERE group_name = 'public'")).scalar() == "system"
        extensions = set(connection.execute(text("SELECT extname FROM pg_extension")).scalars())
        assert {"vector", "pg_trgm"} <= extensions
        assert connection.execute(text("SHOW search_path")).scalar() == '"$user", public'


def test_second_run_is_upgrade_noop(empty_db):
    db.upgrade_database(empty_db)
    assert db.upgrade_database(empty_db) == "upgraded"
    with empty_db.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all() == [HEAD]


def test_a_database_older_than_the_baseline_is_refused_unchanged(empty_db):
    db.upgrade_database(empty_db)
    with empty_db.begin() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = '626f0f9eccf1'"))
    with pytest.raises(RuntimeError, match="upgrade it with release 4.4.x first"):
        db.upgrade_database(empty_db)
    with empty_db.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == "626f0f9eccf1"


def test_tables_without_revision_refused(empty_db):
    with empty_db.begin() as connection:
        connection.execute(text("CREATE TABLE stray (id integer)"))
    with pytest.raises(RuntimeError, match="alembic_version"):
        db.upgrade_database(empty_db)
    assert _tables(empty_db) == {"stray"}


def test_failure_midway_leaves_database_empty(empty_db, monkeypatch):
    monkeypatch.setattr(db, "BASELINE_REVISION", "x" * 40)
    with pytest.raises(Exception):
        db.upgrade_database(empty_db)
    assert _tables(empty_db) == set()


def test_runs_against_given_engine(empty_db, monkeypatch):
    monkeypatch.setenv("DB_SERVER", "nowhere.invalid")
    monkeypatch.setenv("PGDB_PW", "wrong")
    assert db.upgrade_database(empty_db) == "initialized"


def test_production_guard_refuses_before_changing_anything(empty_db, monkeypatch):
    monkeypatch.setenv("ALEMBIC_PRODUCTION_DATABASE", empty_db.url.database)
    with pytest.raises(RuntimeError, match="production"):
        db.upgrade_database(empty_db)
    assert _tables(empty_db) == set()
    assert db.upgrade_database(empty_db, production_confirmed=True) == "initialized"
    assert db.upgrade_database(empty_db, production_confirmed=True) == "upgraded"


def test_empty_guard_name_turns_the_guard_off(empty_db, monkeypatch):
    monkeypatch.setenv("ALEMBIC_PRODUCTION_DATABASE", "")
    assert db.upgrade_database(empty_db) == "initialized"


def test_concurrent_runs_wait_for_each_other(empty_db):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(lambda _: db.upgrade_database(empty_db), range(2)))
    assert results == ["initialized", "upgraded"]


def test_application_user_with_extensions_created_by_an_administrator(empty_db):
    role = "crucible_app_" + uuid4().hex[:8]
    admin = empty_db.execution_options(isolation_level="AUTOCOMMIT")
    app_engine = None
    try:
        with admin.connect() as connection:
            connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'app'"))
            connection.execute(text(f'ALTER DATABASE "{empty_db.url.database}" OWNER TO {role}'))
        with empty_db.begin() as connection:
            connection.execute(text("CREATE EXTENSION vector"))
            connection.execute(text("CREATE EXTENSION pg_trgm"))
        app_engine = create_engine(empty_db.url.set(username=role, password="app"))
        assert db.upgrade_database(app_engine) == "initialized"
    finally:
        if app_engine is not None:
            app_engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'ALTER DATABASE "{empty_db.url.database}" OWNER TO {empty_db.url.username}'))
            connection.execute(text(f"DROP OWNED BY {role}"))
            connection.execute(text(f"DROP ROLE IF EXISTS {role}"))


def test_command_line_upgrades_the_configured_database(empty_db, use_engine, capsys):
    use_engine(empty_db)
    from app.cli.__main__ import main
    assert main(["db", "upgrade"]) == 0
    assert capsys.readouterr().out.strip() == "initialized"


def test_readiness_expects_migration_heads_when_unset(monkeypatch):
    from app.api.routes import misc

    monkeypatch.delenv("EXPECTED_DB_REVISIONS", raising=False)
    assert misc._expected_schema_revisions() == [HEAD]
    assert misc._schema_state([], [HEAD]) == "behind"
    monkeypatch.setenv("EXPECTED_DB_REVISIONS", "b8f2d6e41c07")
    from app.config import get_settings
    get_settings.cache_clear()
    assert misc._expected_schema_revisions() == ["b8f2d6e41c07"]


def test_a_held_lock_stops_the_upgrade_quickly_and_keeps_earlier_migrations(empty_db, monkeypatch, next_migration):
    import time

    from sqlalchemy.exc import OperationalError

    ini, revision = next_migration
    db.upgrade_database(empty_db)
    monkeypatch.setenv("ALEMBIC_LOCK_TIMEOUT", "300ms")
    reader = empty_db.connect()
    reader.execute(text("SET idle_in_transaction_session_timeout = '20s'"))
    reader.execute(text('LOCK TABLE "user" IN ACCESS SHARE MODE'))
    started = time.monotonic()
    try:
        with pytest.raises(OperationalError, match="lock timeout"):
            db.upgrade_database(empty_db, ini)
    finally:
        try:
            reader.rollback()
        finally:
            reader.close()
    assert time.monotonic() - started < 4
    with empty_db.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
    assert db.upgrade_database(empty_db, ini) == "upgraded"
    with empty_db.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == revision


def test_lock_limit_is_not_left_on_pooled_connections_and_empty_means_default(empty_db, monkeypatch):
    monkeypatch.setenv("ALEMBIC_LOCK_TIMEOUT", "")
    db.upgrade_database(empty_db)
    pooled = empty_db.pool.checkedin()
    connections = [empty_db.connect() for _ in range(pooled)]
    try:
        assert pooled and [connection.execute(text("SHOW lock_timeout")).scalar() for connection in connections] == ["0"] * pooled
    finally:
        for connection in connections:
            connection.close()
