# Crucible API

Crucible is the Molecular Foundry's scientific data platform. It stores data from experiments and simulations with its metadata, links it to physical samples and assigns it to projects.

This repository is its API server: a FastAPI service on PostgreSQL with S3-compatible file storage. Access to the data goes through this API and can be done from the [web](https://github.com/MolecularFoundryCrucible/crucible-hub), from [Python](https://github.com/MolecularFoundryCrucible/nano-crucible), or as direct API calls.

The Molecular Foundry deploys Crucible at [crucible.lbl.gov](https://crucible.lbl.gov/). The Crucible ecosystem is open source and can be self-hosted by any lab or institution.

> [!WARNING]
> Despite what the version number suggests, the API is still under active development. Endpoints, parameters, and response formats may change between releases. We'll do our best to document breaking changes in the [changelog](CHANGELOG.md).

## Features

- **Data model**: datasets, samples, projects and instruments with persistent unique identifiers (MFIDs), free-form scientific metadata, and links between records that form a provenance graph.
- **Access control**: role-based permissions granted through projects and custom access groups.
- **Authentication**: OAuth 2.0 authorization code flow backed by OpenID Connect, plus API keys for scripts and instruments.
- **File storage**: multipart uploads and downloads through signed URLs on any S3-compatible object storage.
- **Search**: filtering, sorting, and search of resources and their metadata.
- **Operations**: Alembic migrations, admin CLI, and a published container image.

## Getting started

### API usage

- [Interactive API reference](https://crucible.lbl.gov/api/v4/docs) of the Molecular Foundry deployment.
- [nano-crucible](https://github.com/MolecularFoundryCrucible/nano-crucible), the Python client and CLI.
- [Authentication](docs/sign_in.md) and [permissions](docs/permissions.md).

### Deployment

Each release is published as `ghcr.io/molecularfoundrycrucible/crucible-api:<version>`.

For self-hosting, follow the instructions in [crucible-selfhost](https://github.com/MolecularFoundryCrucible/crucible-selfhost). For other environments, refer to the [authentication settings](docs/sign_in_operations.md), [storage settings](docs/uploads.md) and [database migrations](migrations/README.md) to customize your deployment.

### Development

Requirements: Python 3.11 or later, [`uv`](https://docs.astral.sh/uv/), and PostgreSQL with the `pgvector` and `pg_trgm` extensions.

```bash
uv sync
cp .env.example-localdev .env.local    # fill in the placeholders
DB_CONF_FILE=.env.local uv run python -m app.cli db upgrade
DB_CONF_FILE=.env.local uv run uvicorn app.api.main:app --reload --port 7777
```

## Documentation

| Document | Contents |
|---|---|
| [Documentation index](docs/README.md) | Design and behavior of each part of the API |
| [crucible-selfhost](https://github.com/MolecularFoundryCrucible/crucible-selfhost) | Installing and running your own Crucible |
| [Upgrade guide](docs/upgrading/) | Migrating between API versions |
| [Changelog](CHANGELOG.md) | Changes in each release |

## Versioning

Each release is listed in the [changelog](CHANGELOG.md) and published with its OpenAPI document. Releases that require it include an upgrade guide in [`docs/upgrading/`](docs/upgrading/).

## Contributing

Changes are submitted as pull requests against the `main` branch. Add a changelog entry under `Unreleased` for any change visible to API users, operators or clients. Agentic documentation is in [AGENTS.md](AGENTS.md) with references to [`.agents/skills/`](.agents/skills/).

## Crucible ecosystem

| Repository | Role |
|---|---|
| [crucible-hub](https://github.com/MolecularFoundryCrucible/crucible-hub) | Web interface |
| [nano-crucible](https://github.com/MolecularFoundryCrucible/nano-crucible) | Python client and CLI |
| [crucible-selfhost](https://github.com/MolecularFoundryCrucible/crucible-selfhost) | Guides and example configurations for running your own Crucible |
| [crucible-ingestion](https://github.com/MolecularFoundryCrucible/crucible-ingestion) | Ingestion of instrument data |
| [crucible-worker](https://github.com/MolecularFoundryCrucible/crucible-worker) | RabbitMQ consumers that run ingestion and postprocessing |
| [crucible-upload-uis](https://github.com/MolecularFoundryCrucible/crucible-upload-uis) | Upload interfaces for instrument computers |

## License

BSD 3-Clause. See [LICENSE](LICENSE).
