"""Require a store on every stored file, file version and upload session, and tell stored from catalog-only files by their store."""
from alembic import op
import sqlalchemy as sa

revision = "f7a3d9c2b815"
down_revision = "e5b2c8f1a604"
branch_labels = None
depends_on = None

UNASSIGNED = {
    "associatedfile": "storage_backend = 'gcs' AND store_id IS NULL",
    "file_versions": "store_id IS NULL",
    "upload_sessions": "store_id IS NULL",
}
PATH_RULES = (
    "filename <> '' AND filename NOT LIKE '/%' AND filename NOT LIKE '%/' "
    "AND filename NOT LIKE '%//%' AND filename NOT IN ('.', '..') "
    "AND filename NOT LIKE './%' AND filename NOT LIKE '../%' "
    "AND filename NOT LIKE '%/./%' AND filename NOT LIKE '%/../%' "
    "AND filename NOT LIKE '%/.' AND filename NOT LIKE '%/..'"
)
CONTROLS = "filename !~ E'[\\x01-\\x1F\\x7F]'"
# Catalog-only filenames follow these rules; stored files are exempt. Before, stored meant storage_backend = 'gcs'; now it means having a store.
OLD = {"guard": "storage_backend = 'gcs'", "path": "ck_associatedfile_non_gcs_filename_path", "controls": "ck_associatedfile_non_gcs_filename_controls", "index": "uq_associatedfile_non_gcs_dataset_filename", "where": "storage_backend <> 'gcs'"}
NEW = {"guard": "store_id IS NOT NULL", "path": "ck_associatedfile_catalog_filename_path", "controls": "ck_associatedfile_catalog_filename_controls", "index": "uq_associatedfile_catalog_dataset_filename", "where": "store_id IS NULL"}


def _replace_filename_rules(old, new):
    """Swap the catalog filename rules from one guard to the other. The new checks are added NOT VALID
    and validated after the transaction, so the full-table scan does not block writes. The partial
    index covers only catalog-only rows and is built in the transaction: CREATE INDEX CONCURRENTLY
    would wait on a second upgrade run that is queued for the upgrade lock."""
    for kind, rule in (("path", PATH_RULES), ("controls", CONTROLS)):
        op.execute(f"ALTER TABLE associatedfile ADD CONSTRAINT {new[kind]} CHECK ({new['guard']} OR ({rule})) NOT VALID")
        op.drop_constraint(old[kind], "associatedfile", type_="check")
    op.drop_index(old["index"], table_name="associatedfile")
    op.create_index(new["index"], "associatedfile", ["dataset_id", "filename"], unique=True, postgresql_where=sa.text(new["where"]))
    with op.get_context().autocommit_block():
        for kind in ("path", "controls"):
            op.execute(f"ALTER TABLE associatedfile VALIDATE CONSTRAINT {new[kind]}")


def refuse_unready_files(connection):
    """Stop before any 4.2 change while files need 4.1.x to be fixed, so the database stays where 4.1.x runs.
    The first 4.2 revision calls it too."""
    missing = {table: connection.execute(sa.text(f"SELECT count(*) FROM {table} WHERE {where}")).scalar() for table, where in UNASSIGNED.items()}
    if any(missing.values()):
        counts = ", ".join(f"{table} {count}" for table, count in missing.items() if count)
        raise RuntimeError(f"Rows without a store ({counts}): run python -m app.cli files assign-store --store <id> --commit with crucible-api 4.1.x before upgrading")
    catalog_with_store = connection.execute(sa.text("SELECT count(*) FROM associatedfile WHERE storage_backend <> 'gcs' AND store_id IS NOT NULL")).scalar()
    if catalog_with_store:
        raise RuntimeError(f"{catalog_with_store} catalog-only files name a store; set their store_id to NULL before upgrading")
    # Store types are reserved for stored files; a catalog-only record may no longer use one as its label.
    labelled_as_store = connection.execute(sa.text("SELECT count(*) FROM associatedfile WHERE store_id IS NULL AND storage_backend IN ('gcs', 's3')")).scalar()
    if labelled_as_store:
        raise RuntimeError(f"{labelled_as_store} catalog-only files are labelled with a store type (gcs, s3); relabel them, for example storage_backend = 's3-external', before upgrading")


def upgrade():
    refuse_unready_files(op.get_bind())
    op.execute("ALTER TABLE associatedfile ADD CONSTRAINT ck_associatedfile_stored_has_store CHECK (storage_backend <> 'gcs' OR store_id IS NOT NULL) NOT VALID")
    for table in ("file_versions", "upload_sessions"):
        op.alter_column(table, "store_id", existing_type=sa.String(), nullable=False)
    _replace_filename_rules(OLD, NEW)
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE associatedfile VALIDATE CONSTRAINT ck_associatedfile_stored_has_store")


def downgrade():
    _replace_filename_rules(NEW, OLD)
    for table in ("file_versions", "upload_sessions"):
        op.alter_column(table, "store_id", existing_type=sa.String(), nullable=True)
    op.drop_constraint("ck_associatedfile_stored_has_store", "associatedfile", type_="check")
