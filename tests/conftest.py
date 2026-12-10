import atexit
import json
import os
import tempfile
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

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
from sqlmodel import SQLModel, create_engine
from sqlalchemy import event, text
from sqlalchemy.pool import StaticPool

from app.api.main import app
from app.tables import (
    User, AccessGroup, UserAccessGroupLink, ResourceACL, Resource, Dataset,
    AssociatedFile, IngestionRequest, Project, Sample,
    DeletionRequest, Instrument, AccessGroupJoinRequest, DatasetSampleLink, SampleLink,
    DatasetLink, UploadSession, DeletionAuditLog, DatasetKeywordLink, Thumbnail,
    ResourceEmbedding, UserPreferences, UserRecentResource, PostprocessingRun, FileVersion, UserIdentity, AuthEvent, ApiKey, PasswordToken, LocalCredential, LoginCode, DeviceAuthorization, ResourceSettings, Worker, WorkerDeployment, PipelineRegistration,
)
from app.auth.authentication import authenticate_user
from app.auth.permissions import GroupMembership, PlatformRole, Principal, Role
from app.services.resources import records
from fastapi.testclient import TestClient

@event.listens_for(User, "before_insert")
def _username_for_test_users(mapper, connection, user):
    """Tests that do not care about usernames may leave one out; the database requires it."""
    if user.username is None:
        user.username = "u" + uuid4().hex[:20]


TEST_TABLES = [
    User.__table__, AccessGroup.__table__, UserAccessGroupLink.__table__,
    ResourceACL.__table__, Resource.__table__, Dataset.__table__,
    AssociatedFile.__table__, IngestionRequest.__table__, Project.__table__,
    Sample.__table__, DeletionRequest.__table__,
    Instrument.__table__, AccessGroupJoinRequest.__table__, DatasetSampleLink.__table__,
    SampleLink.__table__, DatasetLink.__table__, UploadSession.__table__,
    DeletionAuditLog.__table__, DatasetKeywordLink.__table__, Thumbnail.__table__,
    ResourceEmbedding.__table__, UserPreferences.__table__, UserRecentResource.__table__, UserIdentity.__table__, AuthEvent.__table__, ApiKey.__table__,
    PostprocessingRun.__table__, FileVersion.__table__, PasswordToken.__table__, LocalCredential.__table__,
    LoginCode.__table__, DeviceAuthorization.__table__, ResourceSettings.__table__, Worker.__table__, WorkerDeployment.__table__, PipelineRegistration.__table__,
]


@pytest.fixture
def use_engine(monkeypatch):
    """Point get_engine() at a test engine for this test."""
    from app.api import dependencies

    def use(engine):
        monkeypatch.setattr(dependencies, "_setup_engine", lambda env_file=None: engine)
        dependencies.get_engine.cache_clear()

    yield use
    dependencies.get_engine.cache_clear()


@pytest.fixture(scope="session")
def _pg_template(worker_id):
    from tests.pg_fixture import template_database

    admin, url, name = template_database(worker_id)
    yield admin, url, name
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    admin.dispose()


@pytest.fixture
def db_engine(request, use_engine):
    """A fresh database per test, returned by get_engine(): a copy of a migrated PostgreSQL template
    when CRUCIBLE_TEST_DB=postgres, else in-memory SQLite."""
    if os.getenv("CRUCIBLE_TEST_DB") == "postgres":
        from tests.pg_fixture import clone_database

        with clone_database(*request.getfixturevalue("_pg_template")) as engine:
            use_engine(engine)
            yield engine
        return
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine, tables=TEST_TABLES)
    # scientific_metadata_new isn't in TEST_TABLES: its scientific_metadata
    # column is JSONB (postgres-only), which SQLite can't compile via
    # create_all. samp.resource.scientific_metadata / ds.resource... are
    # accessed unconditionally by several read routes, so the table must
    # still exist for the lazy load to succeed even when unused.
    with engine.connect() as conn:
        conn.execute(text(
            "CREATE TABLE scientific_metadata_new "
            "(id INTEGER PRIMARY KEY, unique_id VARCHAR, scientific_metadata TEXT)"
        ))
        conn.commit()
    _seed_migration_rows(engine)
    use_engine(engine)
    yield engine


def _seed_migration_rows(engine):
    """The rows the migrations insert, so tests see the same starting data on SQLite as on PostgreSQL."""
    from datetime import datetime, timezone
    import hashlib

    from sqlmodel import Session

    no_parameters = {"additionalProperties": False, "properties": {}, "title": "NoParameters", "type": "object"}
    digest = hashlib.sha256(json.dumps(no_parameters, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    pipelines = {
        "carrier_segmentation": "Postprocessing: segment a sample-carrier photo into one image per sample position.",
        "insitu_aggregation": "Postprocessing: aggregate in-situ spectra into a new linked dataset with a summary plot.",
        "rga_analysis": "Postprocessing: analyze residual gas analyzer (RGA) data.",
        "mosaic_stitch": "Postprocessing: stitch image tiles into a mosaic.",
    }
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        session.add(AccessGroup(group_name="public", group_type="system"))
        session.add_all(PipelineRegistration(name=name, description=description, parameters_schema=no_parameters, schema_hash=digest, last_seen_at=now)
                       for name, description in sorted(pipelines.items()))
        session.add(WorkerDeployment(
            name="before-4.3.0", kind="postprocessing", buckets=[], scales_to_zero=False, registered_by="migration", declared_at=now, last_seen_at=now,
            capabilities=[{"name": name, "description": description, "file_extensions": [], "parameters_schema_hash": digest} for name, description in sorted(pipelines.items())]))
        session.commit()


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
    from app.auth import providers
    from app.storage import gcs

    caches = (config.get_settings, dependencies.get_engine, storage.get_store, gcs.server_credentials, gcs.server_client, gcs.store_credentials, gcs.store_client)
    monkeypatch.setattr(config, "_fetched_secrets", {})
    monkeypatch.setattr(config, "_loaded_env_files", set())
    for cached in caches:
        cached.cache_clear()
    providers.forget_clients()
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
