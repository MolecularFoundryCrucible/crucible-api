from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlmodel import SQLModel


def _flatten(diffs):
    for diff in diffs:
        if isinstance(diff, list):
            yield from _flatten(diff)
        else:
            yield diff


def _normalize(diff):
    kind = diff[0]
    if kind in ("modify_type", "modify_nullable"):
        return (kind, diff[2], diff[3])
    if kind in ("add_column", "remove_column"):
        return (kind, diff[2], diff[3].name)
    if kind in ("add_index", "remove_index"):
        return (kind, diff[1].table.name, diff[1].name)
    if kind in ("add_fk", "remove_fk", "add_constraint", "remove_constraint"):
        constraint = diff[1]
        return (kind, constraint.table.name, constraint.name or ",".join(sorted(c.name for c in constraint.columns)))
    if kind in ("add_table", "remove_table"):
        return (kind, diff[1].name, "")
    raise AssertionError(f"unhandled difference {diff!r}")


KNOWN_DRIFT = {
    ("add_fk", "ingestionrequest", "dataset_mfid"),
    ("add_fk", "ingestionrequest", "file_mfid"),
    ("add_index", "project", "ix_project_project_lead_orcid"),
    ("add_index", "sample", "ix_sample_sample_name"),
    ("add_index", "sample", "ix_sample_sample_type"),
    ("modify_nullable", "associatedfile", "mfid"),
    ("modify_nullable", "project", "project_lead_orcid"),
    ("remove_column", "dataset", "instrument_id"),
    ("remove_column", "dataset", "instrument_name"),
    ("remove_column", "dataset", "project_id"),
    ("remove_column", "dataset", "sha256_hash_file_to_upload"),
    ("remove_column", "project", "project_lead_name"),
    ("remove_column", "sample", "project_id"),
    ("remove_index", "dataset", "idx_dataset_name_trgm"),
    ("remove_index", "dataset", "ix_dataset_instrument_id"),
    ("remove_index", "dataset", "ix_dataset_project_id"),
    ("remove_index", "instrument", "idx_instrument_mfr_trgm"),
    ("remove_index", "instrument", "idx_instrument_name_trgm"),
    ("remove_index", "instrument", "idx_instrument_type_trgm"),
    ("remove_index", "project", "idx_project_id_trgm"),
    ("remove_index", "project", "idx_project_title_trgm"),
    ("remove_index", "sample", "idx_sample_name_trgm"),
    ("remove_index", "sample", "ix_sample_project_id"),
    ("remove_index", "user", "idx_user_firstname_trgm"),
    ("remove_index", "user", "idx_user_lastname_trgm"),
    ("remove_index", "user", "idx_user_username_trgm"),
    ("remove_table", "userprojectlink", ""),
}


def test_migrations_and_models_describe_the_same_schema(db_engine):
    with db_engine.connect() as connection:
        diffs = compare_metadata(MigrationContext.configure(connection), SQLModel.metadata)
    found = {_normalize(diff) for diff in _flatten(diffs)}
    assert found == KNOWN_DRIFT
