---
name: run-checks
description: Use when about to open a pull request, when asked whether something passes, or to reproduce a CI job locally - the test suite and its PostgreSQL server, pyflakes, actionlint and the self-hosting job.
---

# Run the checks

Report only checks you ran, with their output. Pick the smallest set that covers the change, then widen.

## 1. Tests

The tests run on PostgreSQL 17 with pgvector. A session stops at start when `CRUCIBLE_TEST_PG_URL` is unset or its server is unreachable. Start a server once and create the test databases:

```bash
docker run -d --rm --name crucible-pg-test --shm-size=1g -e POSTGRES_PASSWORD=test -p 55432:5432 \
  pgvector/pgvector:0.8.1-pg17 -c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=300
docker exec crucible-pg-test psql -U postgres -c "CREATE DATABASE crucible_pg_test"
docker exec crucible-pg-test psql -U postgres -d crucible_pg_test -c "CREATE EXTENSION vector" -c "CREATE EXTENSION pg_trgm"
docker exec crucible-pg-test psql -U postgres -c "CREATE DATABASE crucible_hub_auth_test"

export CRUCIBLE_TEST_PG_URL=postgresql+psycopg2://postgres:test@127.0.0.1:55432/crucible_pg_test
export HUB_AUTH_TEST_DATABASE_URL=postgresql+psycopg2://postgres:test@127.0.0.1:55432/crucible_hub_auth_test
```

Then:

```bash
uv sync --locked
uv run pytest -q -n auto              # everything that needs no other services
uv run pytest -q tests/test_x.py      # one file while working
uv run python -m pyflakes app scripts # unused or undefined names
```

Each test gets its own copy of a migrated template database. The next session drops the databases an interrupted run left behind. `--shm-size=1g` keeps concurrent `CREATE DATABASE` under `-n auto` from running out of shared memory. The 20 tests that need `HUB_AUTH_TEST_DATABASE_URL` skip without it. Tests never read a local `.env`. The suite takes about a minute with `-n auto`.

## 2. The self-hosting job

For changes to the `Dockerfile`, startup, settings, or sign-in pages, run the CI job itself. It builds the image and runs it in the crucible-selfhost bundle (a sibling checkout, else cloned), in a temporary copy of the checkout, and removes it afterwards:

```bash
uv run python .agents/skills/run-checks/run_ci_job.py selfhost
```

It takes a few minutes and needs Docker with port 8080 free on 127.0.0.1. The bundle's own jobs, with the Hub and ORCID, run in crucible-selfhost. The last line is `JOB PASSED` or `JOB FAILED`.

## 3. Workflow files

After editing `.github/workflows/`:

```bash
docker run --rm -v "$PWD":/repo:ro -w /repo rhysd/actionlint:1.7.7
```

## Never

- Point a test at the staging or production database, or create users there.
- Print a secret or an environment file's contents.
