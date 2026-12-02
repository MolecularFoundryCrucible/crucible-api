# Crucible API

FastAPI and SQLModel service on PostgreSQL that stores scientific records for the Crucible Data Platform.

## Rules

- Changes reach `main` only through a pull request that the user merges. Never push or force-push `main`.
- Never run a migration or write data on staging or production unless the user authorizes that operation.
- Every change to a table in `app/tables.py` needs an Alembic revision; keep a single head.
- Routes never take or return a table class; each gets its own model in `app/models/`.
- A change that API users, operators or clients can see gets one line under `Unreleased` in `CHANGELOG.md` ([Keep a Changelog](https://keepachangelog.com/en/1.1.0/)); internal-only changes get none.
- Versions: the major follows the API version (`/api/vN`); a minor release may change deployment settings, add migrations and remove what the previous release deprecated, each listed under `Upgrade notes`.

## Where things are

| Path | Holds |
|---|---|
| `app/api/routes/` | Routes |
| `app/services/`, `app/utils/` | Logic shared by routes |
| `app/tables.py` | Database tables |
| `app/models/` | Request and response models |
| `app/auth/` | Sign-in: providers, passwords, clients, tokens, sessions |
| `app/storage/` | Storage adapters (`gcs`, `s3`) behind one interface |
| `app/cli/` | Server commands: `python -m app.cli --help` |
| `app/config.py` | Settings, read through `get_settings()` |
| `migrations/` | Alembic revisions and the schema baseline |
| `docs/` | Reference pages and guides: start at `docs/README.md` |

## Skills

Workflows are in `.agents/skills/`, one folder per skill with its `SKILL.md`.

| Skill | Use when |
|---|---|
| `run-checks` | Running tests, the PostgreSQL tests or the self-hosting job locally |
| `change-database-schema` | Editing a table, writing a migration or a data change |
| `add-or-change-route` | Adding, changing, deprecating or removing a route |
| `release` | Preparing a release pull request |

## Work in progress: deep-merge scientific-metadata PATCH (branch `feat/metadata-deep-merge`)

Requested by Tim for crucible-ingestion; review by roncofaber. Not merged, released or deployed.

### Problem

`PATCH /resources/{mfid}/metadata` merged only at the top level (`{**stored, **updates}`). crucible-ingestion stores several files of one dataset under a shared top-level block (`tiff_metadata`, `raman_spectra`, `gc_chromatograms`, each keyed by file name). When files of one dataset are ingested in parallel, each worker PATCHes its block and the last writer drops the entries the others wrote. The row lock (`with_for_update`) serializes the PATCHes but cannot help when each one replaces the whole block. The B30 GC-EC uploader therefore ingests hundreds of `.ASC` files one at a time (40 min to 2 h per set).

### Change

- `merge_metadata()` in `app/api/routes/resources.py` replaces the shallow merge:
  - Where the stored and incoming values are both objects, they merge key by key, recursively.
  - Any other incoming value replaces the stored one. Lists replace lists whole; scalars and objects replace each other.
  - A null is stored as null. It does not delete the key (deliberately not RFC 7386), because ingestors send nulls such as `"injection_volume_uL": null`.
- The row lock is kept, so read, merge and write stay atomic across concurrent PATCHes.
- `POST /resources/{mfid}/metadata?overwrite=true` is unchanged and remains the way to replace the whole document.
- The route is shared by datasets, samples, projects and instruments, so all get the same semantics. The background `write_metadata` (GCS record) receives the merged document.
- Request depth is already bounded by the JSON check in `app/api/main.py` (422 `json_too_deep`), so the recursion is bounded.
- The PATCH docstring and a `CHANGELOG.md` line under Unreleased describe the new behaviour.

### Tests

- `tests/test_metadata_deep_merge.py` (13 tests): nested merge, two sequential PATCHes adding different files under one block, merge at every depth, list replaces list, scalar/object/list replace each other, null leaf replaces the value and keeps siblings, null object stored as null, unchanged top-level behaviour, PATCH with no stored metadata, overwrite still replaces nested objects, samples share the merge, GCS record gets the merged document, inputs are not mutated.
- `tests/test_metadata_concurrency.py::test_concurrent_patches_under_one_nested_block_keep_both_entries` (PostgreSQL only): two parallel PATCHes under `gc_chromatograms` keep all entries.
- Results on 2026-12-01: full suite 3277 passed, 100 skipped (PostgreSQL tests skip without a server); pyflakes clean; metadata tests against local PostgreSQL 17: 18 passed.

### Compatibility: needs a decision before release

- **Crucible Hub metadata editor** (`src/features/resource-metadata/scientific-metadata-editor.tsx`, `scientificMetadataWrite`): it sends a merge PATCH whenever every top-level key is still present, and switches to `POST ?overwrite=true` only when a top-level key is removed. If a user deletes a key inside a nested object, the editor sends the whole new nested object as a merge. Before this change that removed the key; after it, the deleted key silently survives. The Hub should send a replace whenever a key is removed at any depth (or always replace). Hub fixture mode also mirrors the old shallow merge. This was read from a local Hub snapshot dated 2026-09-16; confirm against current Hub code.
- **Clients that re-PATCH a whole document when editing an existing record**: a nested key removed on edit now persists. Affected only if their metadata contains nested objects:
  - sample-creators `routes/uploader_common.py`, `routes/multi_uploader_common.py`, `tools/b30_sputter`
  - crucible-upload-uis `prefect_backend.py`
  - rga-analysis-consumer (re-analysis re-PATCHes; stale nested keys persist if a rerun yields fewer keys)
- **nano-crucible**: `update_scientific_metadata()` defaults to PATCH; its CLI edit commands use `overwrite=True` and are unaffected.
- **crucible-ingestion**: `data_ingestion.py` PATCH (`overwrite=False`) is the intended beneficiary.
