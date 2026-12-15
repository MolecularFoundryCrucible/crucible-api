import atexit
import json
import os
import shutil
import tempfile
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

pytest_plugins = ["tests.worlds.projects", "tests.worlds.instruments"]

TEST_SERVICE_ACCOUNT = "crucible-test@test-project.iam.gserviceaccount.com"
_TEST_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
# Application Default Credentials from a throwaway key file, so signing runs for real without network
# access, and a developer's own Google credentials never reach a test.
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as _key_file:
    json.dump({"type": "service_account", "project_id": "test-project", "private_key_id": "test", "private_key": _TEST_KEY,
               "client_email": TEST_SERVICE_ACCOUNT, "client_id": "1", "token_uri": "https://oauth2.googleapis.com/token"}, _key_file)
atexit.register(os.unlink, _key_file.name)
os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = _key_file.name
# An empty environment file, so a developer's own ./.env (real database and API credentials) never
# reaches a test.
with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as _env_file:
    pass
atexit.register(os.unlink, _env_file.name)
os.environ["DB_CONF_FILE"] = _env_file.name
os.environ.pop("MULTIPART_UPLOAD_SIGNER", None)

for _name, _value in {
    "DB_SERVER": "localhost",
    "DB_USERNAME": "test",
    "DB_DATABASE": "test",
    "PGDB_PW": "test-only",
    "CRUCIBLE_SECRET_KEY": "test-only-secret-key-of-32-characters",
    "RABBITMQ_DEFAULT_PW": "test-only",
    "API_PUBLIC_URL": "https://127.0.0.1:7777",
    "API_PATH": "testapi",
    "STORAGE_STORES": '[{"id": "mf-storage-prod", "display_name": "Test storage", "type": "gcs", "bucket": "mf-storage-prod", "project": "crucible-prod"}]',
    "INGESTION_ENABLED": "true",
    "RMQ_HOST": "localhost",
    "RMQ_USER": "test",
    "RMQ_ROUTING_SUFFIX": "test",
    "PRINTING_ENABLED": "true",
    "MQTT_HOST": "localhost",
    "MQTT_USERNAME": "test",
    "MQTT_PASSWORD": "test-only",
    "PROPOSAL_SYNC_ENABLED": "true",
    "PROPOSAL_DB_URL": "https://proposals.example.org/lookup",
    "PROPDB_APIKEY": "test-only",
}.items():
    os.environ.setdefault(_name, _value)

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError

from app.api.main import app
from app.tables import User
from app.auth.authentication import authenticate_user
from app.auth.permissions import GroupMembership, PlatformRole, Principal, Role
from app.services.resources import records
from fastapi.testclient import TestClient
from tests.pg_fixture import PG_URL, clone_database, template_database

@event.listens_for(User, "before_insert")
def _username_for_test_users(mapper, connection, user):
    """Tests that do not care about usernames may leave one out; the database requires it."""
    if user.username is None:
        user.username = "u" + uuid4().hex[:20]


@pytest.fixture
def use_engine(monkeypatch):
    """Point get_engine() at a test engine for this test."""
    from app.api import dependencies

    def use(engine):
        monkeypatch.setattr(dependencies, "_setup_engine", lambda env_file=None: engine)
        dependencies.get_engine.cache_clear()

    yield use
    dependencies.get_engine.cache_clear()


def pytest_configure(config):
    if hasattr(config, "workerinput") or config.option.help or config.option.collectonly:
        return
    problem = "CRUCIBLE_TEST_PG_URL is not set"
    if PG_URL:
        engine = create_engine(PG_URL, connect_args={"connect_timeout": 5})
        try:
            engine.connect().close()
            return
        except OperationalError as error:
            problem = f"cannot connect to CRUCIBLE_TEST_PG_URL: {error.orig}"
        finally:
            engine.dispose()
    raise pytest.UsageError(f"""The tests need a PostgreSQL server: {problem}

Start one and create the test database:

    docker run -d --rm --name crucible-pg-test --shm-size=1g -e POSTGRES_PASSWORD=test -p 55432:5432 \\
        pgvector/pgvector:0.8.1-pg17 -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=300
    docker exec crucible-pg-test psql -U postgres -c "CREATE DATABASE crucible_pg_test"

then set CRUCIBLE_TEST_PG_URL=postgresql+psycopg2://postgres:test@127.0.0.1:55432/crucible_pg_test""")


@pytest.fixture(scope="session")
def _pg_template(worker_id):
    admin, url, name = template_database(worker_id)
    yield admin, url, name
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def db_engine(_pg_template, use_engine):
    """A fresh database per test, a copy of a migrated PostgreSQL template, returned by get_engine()."""
    with clone_database(*_pg_template) as engine:
        use_engine(engine)
        yield engine


@pytest.fixture
def orcid_provider_settings(monkeypatch):
    def configure(issuer="https://orcid.org", client_id="APP-TEST"):
        from app import config

        monkeypatch.setenv("CRUCIBLE_AUTH_PROVIDERS", json.dumps([{
            "key": "orcid", "display_name": "ORCID", "issuer": issuer, "client_id": client_id, "scopes": "openid",
            "token_endpoint_auth_method": "client_secret_post", "registration": "open",
        }]))
        monkeypatch.setenv("OIDC_ORCID_CLIENT_SECRET", "test-orcid-secret")
        config.get_settings.cache_clear()
    return configure


@pytest.fixture
def hub_client_registered(monkeypatch):
    """Register the Hub as the one sign-in client, so its sessions are accepted."""
    from app import config
    from tests.hub_clients import HUB_TEST_CALLBACK

    monkeypatch.setenv("HUB_AUTH_ENABLED", "true")
    monkeypatch.setenv("HUB_AUTH_CALLBACK_URI", HUB_TEST_CALLBACK)
    monkeypatch.setenv("HUB_AUTH_CLIENT_SECRET", "test-hub-secret-that-is-long-enough-0123")
    config.get_settings.cache_clear()


@pytest.fixture(autouse=True)
def fresh_settings(monkeypatch):
    """Settings are read once per process in production; tests change the environment, so each
    test starts from an empty settings cache, no secrets already fetched, and no engine."""
    from app import config, storage
    from app.api import dependencies
    from app.auth import authentication, providers
    from app.storage import gcs

    caches = (config.get_settings, dependencies.get_engine, storage.get_store, gcs.server_credentials, gcs.server_client, gcs.store_credentials, gcs.store_client)
    monkeypatch.setattr(config, "_fetched_secrets", {})
    monkeypatch.setattr(config, "_loaded_env_files", set())
    for cached in caches:
        cached.cache_clear()
    providers.forget_clients()
    monkeypatch.setattr(authentication, "_PUBLIC_GROUP_ID", authentication._UNSET)
    yield
    for cached in caches:
        cached.cache_clear()
    providers.forget_clients()


@pytest.fixture(autouse=True)
def block_record_bucket(monkeypatch):
    def _refuse():
        raise RuntimeError("tests must not write to the record bucket")
    monkeypatch.setattr(records, "get_default_store", _refuse)


@pytest.fixture
def client(db_engine):
    return TestClient(app)


@pytest.fixture
def auth_as():
    """Override authorize_user for the duration of a test.

    Usage: auth_as("0000-0000-0000-0001", groups=[("proj_x", 5)])
           auth_as("0000-...-0002", groups=[("proj_x", 5, Role.EDITOR)])
           auth_as("0000-...-0003", platform_role=PlatformRole.ADMIN)

    A group may be given as (name, id), (name, id, role) or
    (name, id, role, group_type); the standing defaults to owner so existing
    tests keep the access they had under the pre-role model.
    """
    def _set(user_id, groups=None, platform_role=PlatformRole.NONE,
             is_service_account=False, credential="api_key", authenticated_at=None):
        if groups is None:
            groups = [("test_group", 1)]
        memberships = tuple(
            GroupMembership(id=g[1], group_name=g[0],
                            role=g[2] if len(g) > 2 else Role.OWNER,
                            group_type=g[3] if len(g) > 3 else None)
            for g in groups
        )
        principal = Principal(
            user_id=user_id,
            platform_role=platform_role,
            is_service_account=is_service_account,
            groups=memberships,
            credential=credential,
            authenticated_at=authenticated_at,
        )
        def current():
            from dataclasses import replace

            from sqlmodel import Session, select

            from app.api.dependencies import get_engine
            from app.tables import User

            try:
                with Session(get_engine()) as session:
                    internal_user_id = session.exec(select(User.id).where(User.unique_id == user_id)).first()
            except Exception:
                internal_user_id = None
            return replace(principal, internal_user_id=internal_user_id)

        app.dependency_overrides[authenticate_user] = current

    yield _set
    app.dependency_overrides.pop(authenticate_user, None)


@pytest.fixture
def next_migration(tmp_path):
    """A copy of migrations/ with one revision after the head, which locks the user table. Returns the
    copy's alembic.ini and the new revision."""
    from alembic.script import ScriptDirectory

    repo = Path(__file__).resolve().parents[1]
    shutil.copytree(repo / "migrations", tmp_path / "migrations", ignore=shutil.ignore_patterns("__pycache__"))
    head = ScriptDirectory(str(repo / "migrations")).get_current_head()
    (tmp_path / "migrations" / "versions" / "next.py").write_text(
        f'from alembic import op\n\nrevision = "0next0000001"\ndown_revision = "{head}"\n'
        "branch_labels = None\ndepends_on = None\n\n\ndef upgrade():\n"
        "    op.execute('ALTER TABLE \"user\" ADD COLUMN next_probe integer')\n"
    )
    shutil.copy(repo / "alembic.ini", tmp_path / "alembic.ini")
    return tmp_path / "alembic.ini", "0next0000001"


class _Maker:
    def __init__(self, engine):
        self._engine = engine

    def __getattr__(self, name):
        from sqlmodel import Session

        from tests import factories

        build = getattr(factories, name)

        def call(*args, **kwargs):
            with Session(self._engine, expire_on_commit=False) as session:
                row = build(session, *args, **kwargs)
                session.commit()
                return row
        return call


@pytest.fixture
def make(db_engine):
    """tests.factories bound to the test database, each call committed: make.person("ada")."""
    return _Maker(db_engine)


@pytest.fixture
def act_as(db_engine):
    """Sign in as a stored user, with the platform role and memberships the database gives them."""
    from dataclasses import replace

    from sqlmodel import Session

    from app.auth.authentication import load_principal

    def sign_in(user, **fields):
        def current():
            with Session(db_engine) as session:
                return replace(load_principal(session, user.id), **fields)
        app.dependency_overrides[authenticate_user] = current

    yield sign_in
    app.dependency_overrides.pop(authenticate_user, None)
