import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.cli import db

pytestmark = pytest.mark.skipif(not os.getenv("CRUCIBLE_TEST_PG_URL"), reason="requires isolated test PostgreSQL")

LAST_41_REVISION = "c4d1e7a9b203"


def test_an_upgrade_refused_for_files_without_a_store_stays_where_4_1_can_run():
    from tests.pg_fixture import throwaway_database

    config = Config(str(db.REPO_ROOT / "alembic.ini"))
    with throwaway_database() as engine:
        db._apply_baseline(engine)
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, LAST_41_REVISION)
        with engine.begin() as connection:
            connection.execute(text("""INSERT INTO idtype (mfid, resource_type) VALUES ('ds', 'dataset')"""))
            connection.execute(text("""INSERT INTO dataset (unique_id, dataset_name, public) VALUES ('ds', 'ds', false)"""))
            connection.execute(text("""INSERT INTO associatedfile (mfid, dataset_id, filename, storage_backend, size, sha256_hash)
                                       SELECT 'f1', id, 'a.bin', 'gcs', 1, repeat('0', 64) FROM dataset WHERE unique_id = 'ds'"""))
        with engine.connect() as connection, pytest.raises(RuntimeError, match="Rows without a store"):
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == LAST_41_REVISION
