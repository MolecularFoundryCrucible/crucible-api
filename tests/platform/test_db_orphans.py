import json
from types import SimpleNamespace

from sqlalchemy import text

from app.cli import db as db_cli


def run(capsys, **options):
    code = db_cli._run_orphans(SimpleNamespace(**{"commit": False, "yes_this_is_production": False, **options}))
    return code, json.loads(capsys.readouterr().out)


def test_requests_naming_a_deleted_dataset_are_reported_then_removed_and_the_key_validated(db_engine, capsys):
    with db_engine.begin() as connection:
        connection.execute(text("ALTER TABLE ingestionrequest DROP CONSTRAINT ingestionrequest_dataset_mfid_fkey"))
        connection.execute(text("INSERT INTO ingestionrequest (file_to_upload, dataset_mfid) VALUES ('gone/a.txt', 'deleted-dataset'), ('kept/b.txt', NULL)"))
        connection.execute(text(
            "ALTER TABLE ingestionrequest ADD CONSTRAINT ingestionrequest_dataset_mfid_fkey "
            "FOREIGN KEY (dataset_mfid) REFERENCES dataset (unique_id) NOT VALID"
        ))
    code, report = run(capsys)
    assert code == 1 and [(entry["constraint"], entry["orphans"]) for entry in report["unvalidated"]] == [("ingestionrequest_dataset_mfid_fkey", 1)]
    assert run(capsys, commit=True)[0] == 0
    with db_engine.connect() as connection:
        assert connection.execute(text("SELECT file_to_upload FROM ingestionrequest")).scalars().all() == ["kept/b.txt"]
        assert connection.execute(text("SELECT convalidated FROM pg_constraint WHERE conname = 'ingestionrequest_dataset_mfid_fkey'")).scalar()
    assert run(capsys) == (0, {"mode": "dry-run", "database": report["database"], "unvalidated": []})
