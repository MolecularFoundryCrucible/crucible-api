import argparse
import json
import os
from argparse import Namespace
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_REVISION = "7b3e91d4c2a8"
BASELINE_SQL = REPO_ROOT / "migrations" / "schema" / f"baseline_{BASELINE_REVISION}.sql"
UPGRADE_LOCK = "hashtext('crucible db upgrade')"


def guarded_database() -> str:
    """Name of the database that migrations refuse to touch without explicit confirmation."""
    return os.getenv("ALEMBIC_PRODUCTION_DATABASE", "crucible")


def upgrade_database(engine, alembic_ini: str | Path = REPO_ROOT / "alembic.ini", *, production_confirmed: bool = False) -> str:
    """Bring the database to the latest schema: an empty database gets the baseline schema and
    then the migrations after it; a database Alembic already manages gets the pending migrations.
    Concurrent runs wait for each other."""
    with engine.connect() as lock:
        lock.execute(text(f"SELECT pg_advisory_lock({UPGRADE_LOCK})"))
        lock.commit()
        try:
            return _upgrade(engine, alembic_ini, production_confirmed)
        finally:
            lock.execute(text(f"SELECT pg_advisory_unlock({UPGRADE_LOCK})"))
            lock.commit()


def _upgrade(engine, alembic_ini, production_confirmed: bool) -> str:
    with engine.connect() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar()
        tables = set(inspect(connection).get_table_names(schema="public"))
    guarded = guarded_database()
    if guarded and database == guarded and not production_confirmed:
        raise RuntimeError(f"{database!r} is the production database; pass --yes-this-is-production if that is intended")
    if not tables:
        _apply_baseline(engine)
        result = "initialized"
    elif "alembic_version" in tables:
        _refuse_revisions_before_the_baseline(engine, alembic_ini)
        result = "upgraded"
    else:
        raise RuntimeError("The database has tables but no alembic_version table; refusing to guess its schema")

    config = Config(str(alembic_ini), cmd_opts=Namespace(x=["yes-this-is-production=true"] if production_confirmed else []))
    with engine.connect() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    return result


def _refuse_revisions_before_the_baseline(engine, alembic_ini) -> None:
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory.from_config(Config(str(alembic_ini)))
    with engine.connect() as connection:
        current = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
    unknown = [revision for revision in current if not _known(scripts, revision)]
    if unknown:
        raise RuntimeError(f"The database is at revision {', '.join(unknown)}, which this release does not know; upgrade it with release 4.4.0 first")


def _known(scripts, revision: str) -> bool:
    try:
        return scripts.get_revision(revision) is not None
    except Exception:
        return False


def _apply_baseline(engine) -> None:
    connection = engine.raw_connection()
    # The dump changes session settings such as search_path; close this connection instead of
    # returning it to the pool.
    connection.detach()
    try:
        with connection.cursor() as cursor:
            cursor.execute(BASELINE_SQL.read_text())
            cursor.execute("RESET ALL")
            cursor.execute("CREATE TABLE public.alembic_version (version_num varchar(32) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))")
            cursor.execute("INSERT INTO public.alembic_version (version_num) VALUES (%s)", (BASELINE_REVISION,))
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def sequences_behind(connection) -> list[dict]:
    """Id columns whose sequence would next hand out a value the table already holds. That happens
    when rows are loaded with their own ids (copied from another database) and the sequence is not
    moved past them; the next insert then fails on a duplicate key, which the API reports as a 500."""
    columns = connection.execute(text("""
        SELECT n.nspname, t.relname, a.attname, pg_get_serial_sequence(format('%I.%I', n.nspname, t.relname), a.attname)
        FROM pg_class t JOIN pg_namespace n ON n.oid = t.relnamespace JOIN pg_attribute a ON a.attrelid = t.oid
        WHERE n.nspname = ANY (current_schemas(false)) AND t.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
          AND pg_get_serial_sequence(format('%I.%I', n.nspname, t.relname), a.attname) IS NOT NULL
        ORDER BY 1, 2, 3
    """)).all()
    behind = []
    for schema, table, column, sequence in columns:
        last_value, is_called = connection.execute(text(f"SELECT last_value, is_called FROM {sequence}")).one()
        highest = connection.execute(text(f"SELECT max({_quoted(column)}) FROM {_quoted(schema)}.{_quoted(table)}")).scalar()
        next_value = last_value + 1 if is_called else last_value
        if highest is not None and next_value <= highest:
            behind.append({"schema": schema, "table": table, "column": column, "sequence": sequence, "next_value": next_value, "highest_id": highest})
    return behind


def advance_sequences(connection, behind: list[dict]) -> None:
    """Move each sequence to its table's highest id. The value is read again in the same statement
    and compared with where the sequence is by then, so rows or inserts that arrived since the
    report cannot make this move a sequence backwards or leave it short."""
    for entry in behind:
        target = f"{_quoted(entry['schema'])}.{_quoted(entry['table'])}"
        connection.execute(text(
            f"SELECT setval(CAST(:sequence AS regclass), GREATEST((SELECT max({_quoted(entry['column'])}) FROM {target}), (SELECT last_value FROM {entry['sequence']})))"
        ), {"sequence": entry["sequence"]})


# Foreign keys added NOT VALID over rows that may name a record deleted before the key existed.
ORPHAN_REFERENCES = (
    ("ingestionrequest_dataset_mfid_fkey", "ingestionrequest", "dataset_mfid", "dataset", "unique_id"),
    ("ingestionrequest_file_mfid_fkey", "ingestionrequest", "file_mfid", "associatedfile", "mfid"),
)


def orphaned_references(connection) -> list[dict]:
    """Each such foreign key still to validate, with how many rows name a missing record."""
    found = []
    for constraint, table, column, target, target_column in ORPHAN_REFERENCES:
        validated = connection.execute(text("SELECT convalidated FROM pg_constraint WHERE conname = :name"), {"name": constraint}).scalar()
        if validated is None or validated:
            continue
        orphans = connection.execute(text(
            f'SELECT count(*) FROM "{table}" t WHERE t."{column}" IS NOT NULL '
            f'AND NOT EXISTS (SELECT 1 FROM "{target}" r WHERE r."{target_column}" = t."{column}")'
        )).scalar()
        found.append({"constraint": constraint, "table": table, "column": column, "orphans": orphans})
    return found


def remove_orphaned_references(connection, found: list[dict]) -> None:
    references = {constraint: (target, target_column) for constraint, _, _, target, target_column in ORPHAN_REFERENCES}
    for entry in found:
        target, target_column = references[entry["constraint"]]
        connection.execute(text(
            f'DELETE FROM "{entry["table"]}" t WHERE t."{entry["column"]}" IS NOT NULL '
            f'AND NOT EXISTS (SELECT 1 FROM "{target}" r WHERE r."{target_column}" = t."{entry["column"]}")'
        ))
        connection.execute(text(f'ALTER TABLE "{entry["table"]}" VALIDATE CONSTRAINT "{entry["constraint"]}"'))


def register(groups: argparse._SubParsersAction) -> None:
    commands = groups.add_parser("db", help="Manage the database schema").add_subparsers(dest="command", required=True)
    upgrade = commands.add_parser("upgrade", help="Create the schema in an empty database, or apply pending migrations")
    upgrade.add_argument("--yes-this-is-production", action="store_true", help="Allow running against the production database (ALEMBIC_PRODUCTION_DATABASE)")
    upgrade.set_defaults(handler=_run_upgrade)
    sequences = commands.add_parser("sequences", help="Report id sequences that are behind their tables, which makes inserts fail; run it after loading rows that carry their own ids")
    sequences.add_argument("--commit", action="store_true", help="Move those sequences up to their tables' highest ids; without it nothing is changed")
    sequences.add_argument("--yes-this-is-production", action="store_true", help="Allow --commit against the production database (ALEMBIC_PRODUCTION_DATABASE)")
    sequences.set_defaults(handler=_run_sequences)
    orphans = commands.add_parser("orphans", help="Report rows that name a record deleted before their foreign key existed, for the keys added NOT VALID")
    orphans.add_argument("--commit", action="store_true", help="Delete those rows and validate the keys; without it nothing is changed")
    orphans.add_argument("--yes-this-is-production", action="store_true", help="Allow --commit against the production database (ALEMBIC_PRODUCTION_DATABASE)")
    orphans.set_defaults(handler=_run_orphans)


def _run_upgrade(args: argparse.Namespace) -> int:
    from app.api.dependencies import get_engine

    print(upgrade_database(get_engine(), production_confirmed=args.yes_this_is_production))
    return 0


def _run_sequences(args: argparse.Namespace) -> int:
    """Exit 1 from a dry run that finds a sequence behind, so a check can fail on it."""
    from app.api.dependencies import get_engine

    with get_engine().begin() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar()
        behind = sequences_behind(connection)
        if args.commit and behind:
            _refuse_unconfirmed_production(args, database)
            advance_sequences(connection, behind)
    print(json.dumps({"mode": "commit" if args.commit else "dry-run", "database": database, "behind": behind}))
    return 1 if behind and not args.commit else 0


def _run_orphans(args: argparse.Namespace) -> int:
    """Exit 1 from a dry run that finds a key still to validate."""
    from app.api.dependencies import get_engine

    with get_engine().begin() as connection:
        database = connection.execute(text("SELECT current_database()")).scalar()
        found = orphaned_references(connection)
        if args.commit and found:
            _refuse_unconfirmed_production(args, database)
            remove_orphaned_references(connection, found)
    print(json.dumps({"mode": "commit" if args.commit else "dry-run", "database": database, "unvalidated": found}))
    return 1 if found and not args.commit else 0


def _refuse_unconfirmed_production(args: argparse.Namespace, database: str) -> None:
    guarded = guarded_database()
    if guarded and database == guarded and not args.yes_this_is_production:
        raise RuntimeError(f"{database!r} is the production database; pass --yes-this-is-production if that is intended")
