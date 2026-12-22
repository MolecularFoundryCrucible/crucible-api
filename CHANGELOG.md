# Changelog

## [Unreleased]

### Upgrade notes

- If a worker deployment's pods now use a different service account than the one that registered it, move them as [Deployments](docs/workers.md#deployments) describes.
- To delegate membership management in a project without an admin or owner, promote a member to `admin`.
- Before migration `c4a91e7d52b6`, list the public projects: it makes them private. Tell their admins to publish them again if their datasets and samples may be public.
- Before migration `c4a91e7d52b6`, check that no access group is named `public_project`: it fails if one is.
- Stop the API before running migration `c4a91e7d52b6` and start this release after it: the previous release cannot use the migrated database.

### Added

- `public_sources` on datasets and samples says why a record is public: `direct`, `project` or both.
- `POST /deletion_requests/{request_id}/withdraw` withdraws the caller's own pending deletion request, whose status becomes `withdrawn`; `capabilities.can_withdraw` says whether the caller may.

### Changed

- Publishing a project makes its datasets and samples public, including those added later; their `modification_time` does not change. Needs migration `c4a91e7d52b6`.
- Access lists show public access that comes from the project as an entry with `principal_id` `public_project`, which cannot be removed from the record.
- `access_group_ids` in `GET /account` leaves out the public groups.
- `public_project` is no longer accepted as a `project_id`.
- Adding, changing and removing other project members and reviewing join requests require `admin` in the project, instead of `editor`.
- `deletion_request` in a record's detail returns `requester_id`, `reason`, `reviewer_id` and `reviewer_notes` only to the requester and those who can review the request, and null to other callers.
- The members and settings of a public project or instrument are visible only to its members and to platform contributors and administrators; everyone can read the scientific metadata of a public project.
- Platform contributors can list the members and service accounts of any instrument.
- `GET /resources/{mfid}/metadata` returns an instrument's metadata to every caller.
- Adding a thumbnail requires `contributor` on the dataset, instead of `editor`.
- Sortable text fields of datasets, samples, projects and instruments accept at most 300 characters, first and last names at most 100 and email at most 254; longer values get 422.
- JSON request bodies nested more than 64 levels deep get 422 `json_too_deep`.
- The sign-in code page warns users not to share their code.
- A worker deployment belongs to the account that registered it: workers of another account get 409 `deployment_taken`, also while none of its workers is live.

### Deprecated

- Naming a user by email in a path, body or filter; such responses carry a `Deprecation` header.

### Fixed

- Two simultaneous moves of a dataset or sample no longer leave the first project with access.
- Moving a dataset or sample to another project updates its stored `record.json`.
- Reviewing a deletion request and deleting the same record directly can no longer deadlock.
- Deleting, moving, transferring or assigning an instrument to a dataset or sample can no longer deadlock with an edit or upload to it.
- `can_request_deletion` is true for admins of an empty project or instrument.
- `can_remove` is true on a project's public access entry for callers who can remove it.
- `GET /users/{user_ref}/datasets/{dataset_mfid}` reports a platform contributor's own grant when it is higher than `contributor`.
- API log messages escape carriage returns and line feeds.
- `PATCH /ingestion_requests/{request_id}` refuses any body `id` that differs from the path, 0 included, and ignores a null one.
- Reduced peak memory use when generating thumbnails from large images.
- `DELETE /workers/{worker_id}` removes only a worker the calling service account registered, unless it has the platform admin role.
- Creating a dataset or sample with a hard-deleted dataset's MFID returns 409 while any of its file versions can still be restored, instead of giving the new dataset access to them.

## [4.5.0] - 2026-12-18

### Upgrade notes

- Follow [Upgrading from 4.4 to 4.5](docs/upgrading/4.4-to-4.5.md).
- On 4.4.0 or 4.4.1, complete the [4.4.2 upgrade](docs/upgrading/4.4.1-to-4.4.2.md) first, including the dataset size backfill.
- Consolidate duplicate `CRUCIBLE_AUTH_PROVIDERS` entries into one registration per issuer before upgrading.
- For a legacy Hub registration, move the Hub from `HUB_AUTH_ENABLED`, `HUB_AUTH_CLIENT_ID`, `HUB_AUTH_CALLBACK_URI` and `HUB_AUTH_CLIENT_SECRET` to `CRUCIBLE_AUTH_CLIENTS` and `OAUTH_HUB_CLIENT_SECRET` before upgrading.

### Removed

- The legacy Hub client settings `HUB_AUTH_ENABLED`, `HUB_AUTH_CLIENT_ID`, `HUB_AUTH_CALLBACK_URI` and `HUB_AUTH_CLIENT_SECRET`; the server refuses to start while one is set.
- `AUTH_CACHE_TTL` and `AUTH_CACHE_MAXSIZE`; `settings check` reports them as no longer read.

### Changed

- The server refuses to start when two `CRUCIBLE_AUTH_PROVIDERS` entries share an issuer.
- A revoked or expired API key is refused on every worker on the next request, instead of after up to `AUTH_CACHE_TTL` seconds on workers that had cached it.
- Provider discovery warnings report the HTTP status or error type instead of the underlying HTTP or parsing error message.

## [4.4.2] - 2026-12-17

### Upgrade notes

- Follow [Upgrading from 4.4.1 to 4.4.2](docs/upgrading/4.4.1-to-4.4.2.md).
- After upgrading, run `python -m app.cli datasets sizes --commit --yes-this-is-production`.

### Removed

- The exact `size` filter on `GET /datasets`.

### Added

- `sort` values `unique_id`, `measurement`, `session`, `data_format`, `project`, `instrument` and `owner` on `GET /datasets`, and `unique_id`, `sample_type`, `project` and `owner` on `GET /samples`.
- `sort` values `lead` and `role` on `GET /projects` and `GET /users/{user_ref}/projects`, and `location`, `owner` and `status` on `GET /instruments`.
- `size_gte` and `size_lte` on `GET /datasets` and `GET /datasets/facets`, and `sort=size` on `GET /datasets`.
- `python -m app.cli datasets sizes`, which sets each dataset's size to the total size of its files.
- `GET /instruments/facets` for `instrument_type`, `location`, `manufacturer`, `owner` and `status`, counting each field under every `GET /instruments` filter except its own.
- `GET /projects/facets` for `lead` and the caller's `role`.
- `lead_ref` and `role` filters on `GET /projects`.
- `creation_time_gte`, `creation_time_lte`, `modification_time_gte` and `modification_time_lte` on `GET /projects`, `GET /instruments` and their facet endpoints.
- `facet_query` on `GET /datasets/facets`, `GET /samples/facets`, `GET /instruments/facets` and `GET /projects/facets`, which searches a facet's values, labels and related identifiers.
- `GET /account/username-availability`, which says whether the caller could take a username with `PATCH /account/profile` and, if not, why.
- `kind` on each grant from `GET /resources/{mfid}/access`, naming the `{kind}` of the route that changes it.
- `instrument_type_is_null` and `manufacturer_is_null` on `GET /instruments`, and `lead_is_null` and `role_is_null` on `GET /projects`, also on their facet endpoints.

### Changed

- A dataset's `size` is the total size of its files, or `null` without files, and follows them as files are added, replaced, moved or deleted.
- `GET /datasets/facets` and `GET /samples/facets` count each field under every filter except the filters on that field.
- `measurement`, `data_format`, `session_name` and `instrument_mfid` on `GET /datasets`, `sample_type` on `GET /samples`, and `instrument_type`, `location`, `manufacturer` and `status` on `GET /instruments` are repeatable with OR semantics, also on their facet endpoints.
- A field's values and its `*_is_null=true` filter combine with OR instead of returning 422.
- A request's own `X-Request-ID` of 1-128 letters, digits, `.`, `_`, `:` or `-` is used as its request identifier in logs and the response instead of a generated UUID.
- Changing an instrument's status requires editor instead of admin.
- OpenAPI types instrument `status` as the `InstrumentStatus` enum, publishes the `instrument_id` format, and lists `users` and `projects` as the `{kind}` values of `/resources/{mfid}/access/{kind}/{principal}`.
- An unknown `{kind}` in `/resources/{mfid}/access/{kind}/{principal}` returns 422 instead of 404.

### Fixed

- Catalog file sizes must be between 0 bytes and 10 TiB; negative sizes were accepted.
- `PATCH /account/profile` and `PATCH /users/{user_id}` refuse to clear any account's username with 409 `username_required` instead of failing with 500.
- A username generated after a collision no longer ends its base with a separator before the numeric suffix.
- `PATCH /ingestion_requests/{id}` stores the `ingestion_class` a worker reports for a request made with Auto-detect again.

## [4.4.1] - 2026-12-15

### Upgrade notes

- Upgrade to 4.4.0 before this release: databases older than 4.4.0 can no longer be migrated by it.

### Removed

- The migrations before 4.4.0; new databases start from the 4.4.0 schema baseline (`7b3e91d4c2a8`), and migrations have no downgrade.

### Added

- `authorization_params` on a sign-in provider: extra parameters sent to its authorization endpoint, such as Google's `prompt` and `hd`.

### Changed

- The deprecated `owner_orcid` and `project_lead_orcid` response fields return the person's linked ORCID, or `null` without one, instead of their `unique_id`.

### Fixed

- A first sign-in finished in two browser tabs at once no longer refuses the second tab with "This username is already in use".

## [4.4.0] - 2026-12-14

### Upgrade notes

- If `CRUCIBLE_AUTH_IDENTITY_LOOKUP` is `false`, run `python -m app.cli identity backfill --issuer https://orcid.org --commit` before upgrading.
- Remove `CRUCIBLE_AUTH_IDENTITY_LOOKUP`.
- Run migrations `32a5c0c808df`, `2e65c154c37d`, `626f0f9eccf1` and `7b3e91d4c2a8`.
- Deploy the crucible-hub release without the link confirmation dialog in the same rollout.
- Move any reverse-proxy rule written for `/oauth/password` to `/oauth/sign-in`.
- Follow [Upgrading from 4.3.2 to 4.4.0](docs/upgrading/4.3-to-4.4.md).

### Removed

- `GET` and `POST /oauth/password`.
- `POST /oauth/link/preview`.
- The `dataset.owner_orcid` and `sample.owner_orcid` columns and the `owners backfill` command; a dataset or sample whose stored owner named no user shows no owner.
- The `CRUCIBLE_AUTH_IDENTITY_LOOKUP` setting and the `identity_lookup_off` answer of the linking routes.

### Added

- Providers take `required_claims`, claim values the ID token must carry.
- Providers take `logo_uri`, an icon shown on sign-in pages and returned by `GET /auth/methods`.
- Providers take `max_age_supported`; with `false`, the provider is linked without a fresh sign-in and is not offered for a recent sign-in.
- Providers take `session_step_up` (`never`, `trusted`, `any`): where a sign-in through a provider with `max_age_supported` false counts as recent.
- Providers take `icon`, a mark the API ships (`orcid` or `berkeley-lab`), shown on sign-in pages and returned by `GET /auth/methods`.

### Changed

- Linking a new login is confirmed on an API page that shows the account it joins; a login already on the account skips the page.
- `POST /oauth/link/confirm` answers 201 for a new login and 200 for one already on the account.
- A first sign-in through a provider shows a page to review the name and choose a username; the account is created when the person submits it.
- Link statuses are `linked_to_your_account` instead of `already_yours`, `linked_to_another_account` instead of `linked_elsewhere` and `orcid_of_another`, and `provider_already_linked` instead of `second_orcid`.
- New accounts get an MFID as `unique_id`, also when created with an ORCID, which is linked as their ORCID login.
- `POST /users` takes the ORCID as `user_info.orcid`; `unique_id` is still accepted for it.
- A person can link one login per provider; a second is refused as `provider_already_linked`.
- Removing your own last login that can confirm a recent sign-in is refused as `last_step_up_method`.
- `POST /account/sync-projects` uses only a production ORCID login.
- A provider sign-in that finds no account, a disabled account or a refused login shows the reason on an API page instead of returning `access_denied`.
- `/oauth/authorize` sends the browser to one sign-in page, `/oauth/sign-in`, with the password form where passwords can be used and the identity providers.
- With `required_user`, the sign-in page offers only that account's own logins, and the password form only if it has a password.

## [4.3.2] - 2026-12-11

### Upgrade notes

- Run migrations `8face9ea4092` and `633efc2e0d22`.

### Removed

- The database columns that named a person by ORCID or MFID, now stored by internal user id only: `hubtokenfamily.user_unique_id`, `hublogincode.user_unique_id`, `accessgroupjoinrequest.requester_id` and `reviewer_id`, `project.project_lead_orcid` and `postprocessingrun.requested_by`, with their foreign keys and the triggers that copied them.

## [4.3.1] - 2026-12-10

### Upgrade notes

- Export the columns migration `b691daa39542` drops if you need their values (`dataset.project_id`, `instrument_id`, `instrument_name` and `sha256_hash_file_to_upload`, `sample.project_id`, `project.project_lead_name`, table `userprojectlink`); its downgrade restores them empty.
- Run migrations `3e7a91c4d2b8` and `b691daa39542`.
- Run `python -m app.cli db orphans`; if it reports ingestion requests naming a deleted dataset or file, run it again with `--commit` to delete them and validate the new foreign keys.

### Changed

- Search queries may be 1 or 2 characters long (the five name searches, `/resources/metadata/search` and the `q` filter of `/service_accounts`), so two-letter names such as "Wu" are found; the minimum was 3.
- `/users/search` finds disabled accounts only for administrators in elevated mode, and its results carry `disabled_at`.
- `/resources/metadata/search` refuses more than 200 characters or 10 terms like the other searches, and orders results of equal rank by MFID, so pages are stable.
- Name searches match the start of a name through its trigram index, so dataset searches of 3 or more characters no longer read the whole table.
- Passwords need 8 characters by default, down from 15, and `CRUCIBLE_AUTH_PASSWORD_MIN_LENGTH` can be set from 8 (was 12); the common-password list now also refuses the 100,000 most common passwords of 8 to 11 characters.
- A proposal lookup answered with something other than JSON logs the answer's content type and size.

### Added

- Ingestion requests reference their dataset and file with foreign keys, and `db orphans` reports and removes the requests left by deletions before the keys existed.
- Sign-in methods can be limited to trusted networks: `CRUCIBLE_AUTH_TRUSTED_NETWORKS`, `CRUCIBLE_AUTH_PASSWORD_NETWORKS` and a provider's `networks` ([Authentication configuration](docs/sign_in_operations.md#trusted-networks)).

### Removed

- The database columns and table the API stopped using at 4.0: `dataset.project_id`, `instrument_id`, `instrument_name` and `sha256_hash_file_to_upload`, `sample.project_id`, `project.project_lead_name` and `userprojectlink`.

### Fixed

- Two simultaneous requests adding the same new keyword, dataset-sample link or parent-child link both succeed; one failed with 500.

## [4.3.0] - 2026-12-02

### Upgrade notes

- Run migrations `b6d1f4a9c3e2` and `f5008beed6e8`.
- Deploy this API before postprocessing workers that register (kind `postprocessing`), and before workers that send `deployment`; older APIs refuse both.
- Deploy Crucible Hub 1.9.1 or later before or with this release.
- Give each deployment of workers a name unique to this API (`WORKER_DEPLOYMENT` in crucible-worker, `<namespace>.<deployment>` on Kubernetes), and set `WORKER_SCALES_TO_ZERO=true` where it scales to zero.
- Once the postprocessing workers have registered with their deployments, run `python -m app.cli workers forget before-4.3.0 --commit` to retire the pipelines offered before 4.3.0 that no worker offers.

### Changed

- `PATCH /resources/{mfid}/metadata` merges nested objects key by key, so it no longer removes nested keys; lists and null replace the stored value, and null never deletes a key. Remove keys by replacing the document with `POST ?overwrite=true`.
- `GET /ingestors`, `GET /ingestors/details` and `GET /pipelines` list what deployments of workers declare, kept while their workers are scaled to zero, plus what any live worker offers; details and pipelines add `deployments`, `running` and `last_seen_at`, and a pipeline nothing offers is refused with `unknown_pipeline`.
- An ingestion request naming an ingestor that nothing offers is refused with 422 `unknown_ingestor`; one without an ingestor is not.
- `no_live_worker` is raised only when nothing offering the ingestor or pipeline runs and none of its deployments scales to zero; `store_not_read` checks the buckets its deployments declare.
- Postprocessing parameters are checked against the schema the pipeline's workers register, including read access to the datasets and samples they name (`invalid_record_reference`).

### Added

- `GET`, `POST` and `PATCH /resources/{mfid}/metadata` return an `ETag`; `POST` and `PATCH` accept `If-Match` and answer 412 `etag_mismatch` when the metadata changed since.
- Workers register with kind `postprocessing`, each pipeline with its `parameters_schema` ([Workers](docs/workers.md)).
- Workers register with `deployment` and `scales_to_zero`; `GET /workers/deployments` and `GET /workers/deployments/{name}` list deployments with how many of their workers run, and `DELETE /workers/deployments/{name}` removes one ([Workers](docs/workers.md)).
- `python -m app.cli workers list`, `workers forget` and `workers retire`; retiring fails the requests and runs still waiting for what nothing offers any more.
- Postprocessing runs return `parameters_schema_hash` and `warnings` (`no_live_worker`, `queue_deferred`).

### Fixed

- An upgrade refused for files without a store stops before any 4.2 migration, so 4.1.x can still run `files assign-store`.
- Errors and docs for actions that need a recent sign-in ask for a browser sign-in, which any registered client such as nano-crucible provides, instead of a Hub session; the `hub_session_required` code is unchanged.

## [4.2.0] - 2026-12-01

### Upgrade notes

- Run migrations `f7a3d9c2b815`, `e5b2c8f1a604` and `a8e4f2c61d37`. They stop with counts if a stored file has no store or a timestamp is unreadable; fix those rows and rerun.
- Still on single-store settings: upgrade to 4.1.x and run `files assign-store` first.
- Relabel catalog-only files labelled `"s3"` before upgrading.
- Schedule `python -m app.cli messaging publish-pending` every minute, one at a time, wherever ingestion is enabled.
- To use the RabbitMQ exchanges, import `/usr/share/crucible/rabbitmq/10-crucible-api.json`, bind the workers' queues, then set `RMQ_EXCHANGE=crucible`; keep `RMQ_ROUTING_SUFFIX` until then.
- Clients that send `time_completed` must include a time zone.

### Changed

- Every API timestamp is UTC with `Z`; API key `created_at` and `expires_at` are timestamps instead of dates. `dataset.timestamp` and `sample.timestamp` stay free text.
- `PATCH /ingestion_requests/{id}` refuses a `time_completed` without a time zone (422).
- `POST /datasets/{dataset_mfid}/files` creates catalog-only records only; stored files are uploaded (422 `stored_file_needs_upload`).
- `storage_backend` of a stored file is its store's type (`"gcs"` or `"s3"`) and can be set only on catalog-only records.
- A file is stored when it has a `store_id`; error messages say "stored" and "catalog-only" instead of "GCS" and "non-GCS".
- `POST /files/{file_id}/ingest` and `POST /datasets/{dataset_mfid}/postprocess` no longer answer 503 when RabbitMQ is unavailable; the work is sent later.

### Removed

- The basename lookup for stored files without `storage_path`; they answer 404.
- `files assign-store` and `files backfill-locations`; they remain in 4.1.x.

### Added

- `RMQ_EXCHANGE=crucible` publishes to the topic exchanges `crucible.ingestion` and `crucible.postprocessing` ([Workers](docs/workers.md#messages-and-topology), `docs/asyncapi.yaml`).
- Messages carry `message_id`, `type`, `timestamp`, `content_type` and `app_id`.
- `messaging publish-pending` sends work RabbitMQ did not take at once; `published_at` records when it did.
- Platform administrators create API keys for any account with `POST /users/{user_ref}/apikeys`.
- `never_expires` creates an API key that works until revoked.
- Ingestion requests keep their creation `warnings`, returned by `GET /ingestion_requests` and logged as `ingest_warning`.
- Any account, service accounts included, can register instruments (#291).

### Fixed

- Ingestion requests and postprocessing runs are no longer lost when RabbitMQ is down or cannot route them.
- Membership and platform role changes apply on the next request on every worker.
- `PATCH .../settings` answers an unknown `default_store_id` with 422 `unknown_store`.
- `api_key_status` no longer shows an expiry for keys that never expire.

## [4.1.1] - 2026-11-25

### Upgrade notes

- Needs migration `c4d1e7a9b203`, which adds the `workers` table.
- `GET /ingestors` lists only what live ingestion workers register, and is empty until they send `PUT /workers/{worker_id}` ([Workers](docs/workers.md)); deploy workers that register before this release.

### Added

- Workers register what they can do with `PUT /workers/{worker_id}` using a service account key (renewed by heartbeat, removed with `DELETE`), and administrators and support list them with `GET /workers`.
- `GET /ingestors/details` describes each ingestor of the live workers with its description and file extensions, and with `file_name` suggests the ingestors for a file.
- `POST /files/{file_id}/ingest` returns `warnings` (`no_live_worker`, `store_not_read`) when no live worker can take the request; it is queued either way.
- A project or instrument default store that is no longer configured is reported as a `default_store_unavailable` warning in `warnings` on the upload initiation response (the upload goes to the next default) and on `GET` and `PATCH` of the record's settings.

## [4.1.0] - 2026-11-24

### Upgrade notes

- Storage is configured only with `STORAGE_STORES`: `STORAGE_BACKEND`, `UPLOAD_BUCKET`, `STORAGE_READ_BUCKETS`, `GCS_PROJECT`, `S3_ENDPOINT_URL`, `S3_PUBLIC_URL`, `S3_REGION`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `MULTIPART_UPLOAD_BUCKET`, `MULTIPART_UPLOAD_SIGNER` and `MULTIPART_UPLOAD_PROJECT` are retired, and the server refuses to start while one is set. Files stored earlier answer 503 `store_unavailable` until `files assign-store` records their store ([Moving from the single-store settings](docs/uploads.md#moving-from-the-single-store-settings)).
- Needs migration `afcc2eef5a87`, which adds `store_id` to files, file versions and upload sessions, and the `resource_settings` table.
- Needs migration `10316c999378`, which adds `filename` and `ingestion_requests` to `file_versions`.
- On Google Cloud Storage, replaced content is kept in `file_versions` and removed by `storage cleanup`, as on S3, instead of being marked with `customTime` for a bucket lifecycle rule; `files restore` now works there. Schedule `python -m app.cli storage cleanup` with `STORAGE_CLEANUP_ENABLED=true`, or replaced and deleted content is kept indefinitely. The bucket's `daysSinceCustomTime` rule can be dropped once objects marked before the upgrade are gone.
- Needs migration `b0e044b67c87`: API keys still held only in plain text are copied into the hashed key table, and the plain-text `apitoken` table is dropped; a rollback to 3.3.1 then has no API keys.
- API key items no longer have `older_routes`.
- The routes deprecated in 4.0.0 are removed, except `POST /users/resolve`: `GET /account/join_requests`, `POST /access_groups/{group_name}/join`, `GET /users/{user_ref}/apikey/verify`, the four postprocessing aliases, `GET` and `POST /resources/{mfid}/access_groups`, and `POST` and `DELETE /users/{user_ref}/access_groups/{group_name}`.
- `/auth/hub/*` is removed: use `/oauth/authorize`, `/oauth/callback/{key}`, `/oauth/token` and `/oauth/revoke`. A provider with `"legacy_callback": true` now stops the server; `false` is still accepted.
- The administrator routes for custom access groups are removed: `POST /access_groups`, `GET /access_groups/{group_name}` and `GET /access_groups/{group_name}/users`; projects and instruments have their own member routes.
- The 19 routes removed in 4.0.0, which answered 410 `route_removed`, are gone and answer 404.

### Removed

- `cloudbuild.yaml` and `cloudbuild.release.yaml`: the Foundry deploys the GHCR images that `release-image.yml` publishes.
- `scripts/cleanup_hub_auth.py` and the image's `/root/.venv` and `/root/scripts` links: run `/app/.venv/bin/python -m app.cli auth cleanup`.
- The Docker Compose bundle and its guide moved to [crucible-selfhost](https://github.com/MolecularFoundryCrucible/crucible-selfhost), which runs the published image.
- `python -m app.cli api-keys import`: the migration copies the keys.

### Added

- Several stores in one deployment: `STORAGE_STORES` and `STORAGE_DEFAULT_STORE`, per-store credentials, `GET /storage/stores`, a `store_id` field on file responses and upload requests, project and instrument settings (`GET` and `PATCH /projects/{project_ref}/settings` and `/instruments/{instrument_ref}/settings`) with a `default_store_id`, `python -m app.cli storage stores` and `python -m app.cli files assign-store`. `docs/stores.example.json` shows a configuration.
- `python -m app.cli files backfill-locations` records the path and generation of files stored before multipart uploads (with `--generations`, also the generation of files that have a path), so the basename lookup can be retired.
- Release images are published to `ghcr.io/molecularfoundrycrucible/crucible-api` for amd64 and arm64.
- Deleting a file or hard-deleting a dataset keeps the stored content, with the file's ingestion requests, for `FILE_VERSION_RETENTION_DAYS` before `storage cleanup` removes it. Dataset admins list, restore and purge deleted files with `GET /datasets/{dataset_mfid}/deleted_files`, `POST /datasets/{dataset_mfid}/deleted_files/{file_mfid}/restore` and `DELETE /datasets/{dataset_mfid}/deleted_files/{file_mfid}`.

### Changed

- `storage check` checks every store, or the one named by `--store`.
- A file whose store is not configured answers 503 `store_unavailable` for download links, replacement and restore.
- Every commit on `main` is published to `ghcr.io/molecularfoundrycrucible/crucible-api` as `:sha-<commit>` and `:main`; a release tag adds `X.Y.Z` and `X.Y` to that image instead of building a new one, so a release has the digest staging ran.
- A sign-in provider whose discovery document lists an `authorization_endpoint`, `token_endpoint`, `jwks_uri` or `userinfo_endpoint` that is not `https` is unavailable; `http` is accepted only on loopback for a loopback issuer, as for a local test provider.
- Demoting or removing a project member drops their cached API keys, so the change applies at once on the worker that served it and within `AUTH_CACHE_TTL` on the others.
- `DELETE /files/{file_id}` returns 409 `replace_in_progress` with the `upload_id` while a replacement of the file is in progress.
- New MFIDs follow the final UUIDv7 standard (mfid 2.0), so they sort before MFIDs created earlier; MFIDs are tie-breakers only, never a creation order.
- The sign-in code page names the program the code is for and has a Copy button.
- The Compose bundle serves the API at `/api/v4`, and everything under `/api/v3` answers 308 to it; an existing installation registers the new ORCID callback and points the Hub at `/api/v4` (`compose/docs/operations.md` in crucible-selfhost).

## [4.0.1] - 2026-11-17

### Added

- `GET /oauth/code` shows a sign-in code to copy into a program; every public client may use it as `redirect_uri` when the browser cannot reach the program on its computer (Chrome's local network rules, WSL, SSH).

### Fixed

- Creating an instrument answered 500 on PostgreSQL: its two access groups are inserted together, which failed because the group type was bound as text instead of the database enum. Access group types, platform roles and join request roles now bind as their enums, so several rows of those tables can be inserted at once.
- Device sign-in works in Chrome: the code form's security policy lists the identity providers, since Chrome checks it on every redirect after the form is submitted.

### Changed

- When an identity provider refuses a sign-in's code exchange, the log names its error and description, with the code removed.
- The Compose bundle runs Hub 1.8.0 instead of its pre-release 1.8.0-alpha.1.

## [4.0.0] - 2026-11-17

Crucible authenticates users itself, instruments gain members who read their datasets, and records share one response shape. This release contains everything listed under 4.0.0a1 below, and the following. Upgrading: `docs/upgrading/3.3-to-4.0.md`.

### Breaking changes

- Instruments have members, like projects: `GET`, `POST`, `PATCH`, `DELETE /instruments/{instrument_ref}/users/{user_ref}` (roles `viewer`, `editor`, `admin`); user and project grants on an instrument through `/resources/{mfid}/access/...` return 409 `use_instrument_members`. Needs migrations `3b8e5d1f7c24` and `9d4a2c7e6f13`.
- Every instrument member reads the datasets assigned to the instrument, at `viewer` and never more; the migration makes today's owners, admins and editors members.
- Transferring an instrument keeps the previous owner as an `admin` member, and a service account cannot own an instrument.
- `instrument_name` is no longer an input: dataset create and update return 422 for a name (`null` is ignored), and the `instrument_name` filter on `GET /datasets` returns 422; use `instrument_id` or `instrument_mfid`.
- Records have one shape: `owner` (a `UserPublicRead`) on every record and by default on lists and search, project `resource_type`, `role` on datasets and samples, a typed `deletion_request`, and the project member shape for instrument `members`.
- Parent and child routes and a sample's embedded `datasets` return full responses without nested links; sample `include_datasets` defaults to false.
- `capabilities.can_delete` follows direct deletion (owners only): true for dataset and sample owners, false for project and instrument admins who are not the owner.
- Needs migration `119e02fa5b77`: every account without a username gets one generated from its name, and a username becomes required; the `username_required` refusal of `POST /account/password` is gone.
- API keys from before 4.0 authenticate only after `python -m app.cli api-keys import --commit`; the server no longer reads or writes plain keys, and service-account keys are named keys with the `crucible_` prefix.

### Added

- `affiliation=instrument` on dataset lists, facets and search, for datasets read through instrument membership; `affiliation=member` on instruments.
- `python -m app.cli instruments check [--commit]` reports, and repairs, instrument grants that do not match membership and dataset assignment.
- `owner_ref` names a user in create bodies, `new_owner_ref` in ownership transfer; the owner filter `owner_ref` is repeatable and exists on project lists and search and on metadata search too.
- `python -m app.cli api-keys import [--commit]` copies API keys from before 4.0 into the hashed key table.
- Settings `CRUCIBLE_AUTH_MAX_PENDING_ACCOUNTS` (100), `CRUCIBLE_AUTH_HASH_QUEUE` (8), `CRUCIBLE_AUTH_HASH_WAIT_SECONDS` (10), `CRUCIBLE_AUTH_ADDRESS_FREE_FAILURES` (10) and `CRUCIBLE_AUTH_LONGEST_ADDRESS_DELAY_SECONDS` (60); every sign-in limit is listed in `docs/sign_in_operations.md`.

### Deprecated

- Request names `owner`, `owner_orcid`, `project_lead*` and `new_owner`, replaced by `owner_ref` and `new_owner_ref`; the `owner_id` filter, replaced by the repeatable `owner_ref`; `owner_id_is_null`, replaced by `owner_is_null`.
- Response fields `owner_orcid`, `lead`, `project_lead_orcid`, and on datasets and samples `project_id`, `instrument_id` and `instrument_name`, replaced by the nested `owner`, `project` and `instrument`.
- `older_routes` on API key items, always false.

### Changed

- The Docker Compose installation guide is a quick start; HTTPS, sign-in methods, the Hub, file storage, operations and troubleshooting each have a page in `deploy/compose/docs/`.
- The pages that set a password (password link, registration) check the length rule and the confirmation as the user types, and their hints and messages are shorter.
- With passwords enabled, the sign-in page is the username and password form, with the listed identity providers offered below it; the separate method-choice page remains only for several providers without passwords. `provider=` still goes straight to one method.
- The sign-in pages served by the API (method choice, password sign-in, password link, registration, program and device approval, result pages) share one layout: a narrower card, larger controls, boxed error messages, request details as a list, and a full-width layout on phones.
- Password registration is refused while `CRUCIBLE_AUTH_MAX_PENDING_ACCOUNTS` accounts wait for approval, and IPv6 clients are counted per /64 network.
- Rotating a service account's key revokes every key it holds.

### Fixed

- The instrument members migration also makes project members with a grant on an instrument its members, turns `contributor` into `editor`, and passes an instrument owned by a service account to its highest-ranking member; `instruments check` reports instruments left without an owner.
- The `public` filter on `GET /datasets` and `GET /samples` reads the public grant, as responses do; on samples it returned 500.
- The server checks every cursor signing key at startup, instead of answering list requests with 500.
- Rewriting a stored dataset, sample or instrument record keeps an owner that matches no user, instead of erasing it.
- `/oauth/authorize` without `redirect_uri` answers 400 instead of redirecting to a broken address.

### Security

- Dependencies: `opentelemetry-api` 1.45.2, which fixes slow parsing of crafted `traceparent` headers.
- A pepper given as `CRUCIBLE_AUTH_PEPPER_VERSION` is used; passwords were stored without it.
- An attempt refused because its address is delayed no longer computes a password hash, at most `CRUCIBLE_AUTH_HASH_QUEUE` checks wait for a slot, and a check that finds no slot is not counted against the account.

## [4.0.0a1] - 2026-11-11

Pre-release of 4.0.0 for testing; the final release keeps this list.

The API signs users in itself: it is an OAuth 2.0 authorization server with several identity providers, passwords, device sign-in and named API keys, and it no longer depends on the Hub or on ORCID to do so. All routes remain under `/api/v3`. Operators and client authors: follow [Upgrading from 3.3.1 to 4.0.0](docs/upgrading/3.3-to-4.0.md). Database migrations `7c1e4a9d2f60` to `c41d7e9a52b6`.

### Breaking changes for operators

- Sign-in settings: `CRUCIBLE_AUTH_PROVIDERS` with `OIDC_{KEY}_CLIENT_SECRET` replaces `HUB_AUTH_ORCID_*`, `ORCID_CLIENT_ID` and `ORCID_CLIENT_SECRET`; `CRUCIBLE_AUTH_CLIENTS` with `OAUTH_{KEY}_CLIENT_SECRET` replaces `HUB_AUTH_*`, and setting both stops the server.
- `API_PUBLIC_URL` and `API_PATH` replace the YAML settings files in the image and `API_CONF_FILE`.
- `CRUCIBLE_SECRET_KEY`, the cursor signing keys and every client secret must be at least 32 characters; the server refuses to start otherwise.
- Identity providers return to `<API>/oauth/callback/{key}`; `"legacy_callback": true` keeps `<API>/auth/hub/callback` for an ORCID application registered earlier.
- After the migration, run `python -m app.cli identity backfill` and `python -m app.cli owners backfill` once, then set `CRUCIBLE_AUTH_IDENTITY_LOOKUP=true`.
- Uploads need `MULTIPART_UPLOAD_ENABLED=true`; `LEGACY_UPLOAD_TOKEN_DOWNSCOPE` is no longer read.
- The image runs as an unprivileged user (uid 10001) with its code in `/app`; a read-only root filesystem needs `/tmp` and `/dev/shm` writable.
- Request bodies are limited to 10 MiB (`API_MAX_BODY_MIB`) and 20 MiB for thumbnails (`API_MAX_THUMBNAIL_BODY_MIB`), returning 413 `body_too_large`; thumbnail sources to 14 MiB.
- Compose bundle: reachable only from the local host unless `CRUCIBLE_BIND_ADDRESS` is set; plain HTTP is refused for any name but `localhost`; passwords are enabled by default and need the new secret `CRUCIBLE_AUTH_PEPPER`; ORCID sign-in moved to `compose.orcid.yaml`; Docker Engine 28 is required.

### Breaking changes for clients

- Removed, returning 410 `route_removed` with the replacement named: the browser pages that issued a single API key (`/auth/login`, `/auth/callback`, `/auth/apikey`, `/auth/apikey/regenerate`, `/login`, `/auth`, `/user_apikey`).
- Removed: the single-key routes `GET /account/apikey`, `POST /account/apikey/regenerate`, `POST /users/{user_ref}/apikey` and `POST /users/{user_ref}/apikey/regenerate`; use `/account/apikeys`.
- Removed: the resumable and token upload routes `POST /datasets/{dataset_mfid}/upload/initiate`, `/upload/initiate/multipart` and `/upload/complete`; use `/upload/multipart`.
- Removed: `POST /datasets/{dataset_mfid}/files/{file_id}/ingest`, `GET /datasets/{dataset_mfid}/samples`, `GET /users/by-username/{username}`, `GET /users/{user_ref}/datasets` and `GET /users/{user_ref}/samples`.
- `POST /datasets/{parent}/children/{child}` and `POST /samples/{parent}/children/{child}` return MFIDs and `relationship_type` instead of internal ids; the keyword routes no longer return `id`.
- Five OpenAPI schemas are renamed: `DatasetLinkRead`, `SampleLinkRead`, `KeywordRead`, `ResourceAccessGroupRead`, `IngestionRequestRead`.
- `GET /keywords` and `GET /keywords/{keyword}` require authentication.
- `POST /projects`: only an administrator may name another user as the lead (403 `lead_must_be_caller`), and a service account cannot be a lead (422).
- `PATCH /datasets/{id}` and `PATCH /samples/{id}` refuse `public` (422); use `PUT` or `DELETE /resources/{mfid}/access/public`.
- `PATCH /ingestion_requests/{id}` changes only `status`, `time_completed` and `ingestion_githash`; `ingestion_class` must be 1 to 128 letters, digits, dots, hyphens or underscores.
- Changes to human administrators (their platform role, their profile, their keys) and promoting a service account to administrator need a browser session with a recent sign-in; an API key gets 403 `hub_session_required`.
- Starting an upload on a server with uploads disabled returns 501 `feature_disabled` instead of 503.
- `POST /users/resolve` and `POST /datasets/first_thumbnails` accept at most 1000 entries per list.
- `POST /users` no longer creates an API key.

### Added

- OAuth 2.0 authorization server: `GET /oauth/authorize`, `POST /oauth/token`, `POST /oauth/revoke` and metadata at `/.well-known/oauth-authorization-server`, with PKCE, rotating refresh tokens and `iss` on every answer.
- Client registry `CRUCIBLE_AUTH_CLIENTS`: confidential clients with a secret, and public clients such as the nano-crucible command line (PKCE, loopback redirects, a confirmation page).
- Several OpenID Connect identity providers (`CRUCIBLE_AUTH_PROVIDERS`), each with a registration mode (`closed`, `approval`, `open`); `GET /auth/methods` lists the sign-in methods.
- Device sign-in (RFC 8628): `POST /oauth/device_authorization` and the approval pages at `/oauth/device`.
- Password sign-in (`CRUCIBLE_AUTH_PASSWORD_ENABLED`): Argon2id with a pepper, attempt limits per account and per address, one-time password links, `POST /account/password`, `DELETE /users/{user_ref}/password`, and registration that waits for approval (`CRUCIBLE_AUTH_PASSWORD_REGISTRATION`).
- Linked identities: a user links, lists and removes sign-in methods (`/account/identities`, `/oauth/link/*`); administrators use `/users/{user_ref}/identities`. User objects include `orcid`, `orcid_verified` and `sign_in_methods`.
- Named API keys: `POST`, `GET`, `PATCH` and `DELETE /account/apikeys`, stored as hashes; administrators list and revoke with `/users/{user_ref}/apikeys`.
- Sessions: `GET` and `DELETE /account/sessions`; administrators use `/users/{user_ref}/sessions`.
- Sign-in history: `GET /account/auth-events` and, for administrators, `GET /users/{user_ref}/auth-events`.
- Accounts: `GET /users?pending=true`, `POST /users/{user_ref}/approve` and `/reject` for waiting accounts; `POST /users/{user_ref}/disable` and `/enable`; reserved usernames; every new user gets a username.
- `GET /features` lists the optional features of a deployment and whether each is enabled.
- Dataset `capabilities` include `can_delete_files`.
- Projects have `proposal_sync`, and `RESERVED_PROJECT_ID_PATTERN` reserves a project naming scheme for administrators (403 `project_id_reserved`); proposal sync adds users only to such projects.
- Server commands: `db sequences`, `identity backfill`, `identity move`, `owners backfill`, `admin password-link`, `admin set-role`, `admin pending`, `admin approve`, `admin reject`, `auth cleanup`, `auth end-sessions`, `auth revoke-passwords` and `auth rewrite-issuer`.
- Compose bundle: an hourly `auth-cleanup` service, files in `deploy/compose/local/` to adjust certificates and trusted proxies, and the nano-crucible client registered by default.
- The project is released under the BSD 3-Clause License.

### Changed

- `affiliation` combines with an exact owner filter as an intersection; the combination returned 422 before.
- The `owner_id` filters accept a unique_id, linked ORCID, username or email; wherever the API takes a user, an ORCID also finds a user through a linked identity.
- Dataset and sample owners are read from the owner's user record; a stored owner that matches no user is shown as none, and instrument `owner_orcid` can be null.
- `public` in responses and stored records is read from the public access grant, and publishing updates the stored record.
- `POST /account/sync-projects` uses the user's linked ORCID, returns 502 when the proposal service is unreachable, and skips projects pending deletion.
- Samples, projects and instruments record the API version that wrote them, as datasets do.
- Generated usernames keep accented and non-Latin names readable.
- Migrations commit one by one and wait at most `ALEMBIC_LOCK_TIMEOUT` (5 s) for a table lock.
- The `/auth/hub/*` routes are deprecated wrappers around the `/oauth/*` routes, kept for Hub releases before 1.8.0.
- The API warns at startup when its public address is plain HTTP on anything but localhost.

### Fixed

- Editing a dataset no longer publishes or unpublishes it.
- `POST /users` returns 409 for a duplicate or for an ORCID linked to another user, also under simultaneous requests, and checks before calling the proposal service.
- Provider discovery works for issuers with a trailing slash.
- Large JSON bodies, the device approval page and the start of linking no longer block other requests on the same worker.

### Removed

- The `crucible_login_session` cookie and the `<API>/auth` ORCID redirect, with the browser key pages.
- The one-off data scripts in `migrations/data/`; data steps for upgraded installations are server commands.

### Security

- A device approval is accepted only from the user who signed in for it.
- Ending all of a user's sessions also cancels sign-ins that were approved but not finished.
- The refresh grace applies only to a token its holder used, so a copied token cannot keep renewing itself.
- Sessions approved with a device code cannot create keys, end sessions or change sign-in methods (403 `browser_sign_in_required`).
- Sign-in refuses ID tokens that list another audience or issuer, and uses one browser cookie per sign-in.
- The per-address attempt limit delays for at most a minute, so one user behind a shared address cannot lock out the others.
- API keys cannot reach the server log.
- Renaming a stored file follows the upload filename rules; `%` and `_` in a user search match as text; MFID and ORCID checks reject a trailing newline; a malformed `POST /account/password` is answered without repeating the submitted values.
- Compose bundle: `/api/v3/metrics` is not served to the outside, containers have a read-only root filesystem, and the guide encrypts database backups.
- Dependencies: Authlib 1.9.5 and `pyasn1` 0.6.5 with their security fixes.

## [3.3.1] - 2026-11-02

Maintenance: a much smaller image, SQLAlchemy 2.1, and the removal of a route that rotated API keys on a GET. No migration.

### Removed

- `GET /regenerate_apikey`, deprecated since June 2026: it rotated the key on a GET with the session cookie, so any page could trigger it. Use `POST /auth/apikey/regenerate` (browser) or `POST /account/apikey/regenerate` (Hub).

### Changed

- SQLAlchemy 2.1, which makes psycopg 3 the default for `postgresql://` URLs; the server names `postgresql+psycopg2://`, and test database URLs (`CRUCIBLE_TEST_PG_URL` and the others) must too.
- cachetools 7.
- The image builds on `python:3.11-slim-trixie` without unused libraries (cloudevents, h5py, imageio, networkx, numpy, pg8000, pytz, nano-crucible): about 330 MB instead of 1.4 GB.
- The OpenAPI document is no longer tracked; CI generates it on each merge to `main` (workflow artifact) and attaches `crucible-api.json` and its digest to each GitHub release.
- The image no longer takes a `BRANCH_NAME` build argument; `/health` still reports `BRANCH_NAME` when set at runtime.

## [3.3.0] - 2026-10-30

File storage for self-hosting: an S3 adapter, SeaweedFS in the Compose bundle, kept versions of replaced files, and Google storage without a key.

### Upgrading from 3.2.1

- Database: migration `564d0bd33a5c` (one new table, `file_versions`), applied by `python -m app.cli db upgrade` before deploying; then `EXPECTED_DB_REVISIONS` is `564d0bd33a5c`.
- Google storage: the server no longer reads `GCS_SA` and acts as `MULTIPART_UPLOAD_SIGNER` for every storage operation, so the signer needs object access on the record bucket (and read access on `STORAGE_READ_BUCKETS`). Remove `GCS_SA_VERSION`; `settings check` reports it.
- Clients: the legacy upload routes are deprecated; self-hosted servers on S3 need nano-crucible 3.3.0 or later.

### Added

- S3-compatible storage: `STORAGE_BACKEND=s3` with `S3_ENDPOINT_URL`, `S3_PUBLIC_URL`, `S3_REGION`, and the secrets `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`.
- `python -m app.cli storage check` tests the configured storage end to end.
- On `s3`, replaced files are kept for `FILE_VERSION_RETENTION_DAYS` (14), restorable with `python -m app.cli files restore`, and deleted afterwards by `python -m app.cli storage cleanup` when `STORAGE_CLEANUP_ENABLED=true`.
- Empty files on the signed multipart upload (`size` 0, no parts).
- Compose bundle: SeaweedFS (profile `bundled-storage`), `CRUCIBLE_FILES_DIR`, a `files-backup` service, the hourly cleanup (on by default), and a Google bucket option (`CRUCIBLE_STORAGE_BACKEND=gcs`); see `deploy/compose/README.md`.

### Changed

- On `gcs`, the server uses Application Default Credentials, impersonating `MULTIPART_UPLOAD_SIGNER` when it is set; `MULTIPART_UPLOAD_PROJECT` is optional.
- `GET /datasets/{dataset_mfid}/download_links` signs the links in parallel.
- On `s3`, the legacy upload routes answer 501 `legacy_upload_unavailable`, and a file without a stored location answers 404 instead of 500.
- `STORAGE_BACKEND=s3` refuses a Google `S3_ENDPOINT_URL`.
- `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY` must be one line.
- The Compose bundle runs the Hub from its published image (1.7.1) and builds the API image once.

### Deprecated

- `POST /datasets/{dataset_mfid}/upload/initiate`, `/upload/initiate/multipart`, and `/upload/complete` (with a `Deprecation` header; their request log lines name the client's User-Agent): use `/upload/multipart`.

### Removed

- `GCS_SA`: use Application Default Credentials (`GOOGLE_APPLICATION_CREDENTIALS` for a key file).

### Fixed

- A Google storage error during multipart completion or abort, or while writing an empty file, answers 503 instead of 500.
- An empty-file upload whose SHA-256 is not the empty hash is refused when it starts (422).
- An abort or the cleanup job during completion no longer leaves the assembled object in storage.

## [3.2.1] - 2026-10-28

Dependency upgrades, a deployment settings check, and release images. No migration; responses unchanged.

### Added

- `python -m app.cli settings check` checks rendered Kubernetes manifests against the startup checks (`--server`, `--database`, `--verify-secrets`).
- Release images: a `vX.Y.Z` tag builds one image in `crucible-api-releases` with `cloudbuild.release.yaml`.

### Changed

- Dependency upgrades, including FastAPI 0.162, uvicorn 0.54, gunicorn 26.2, and SQLModel 0.0.48; response field names are kept.

## [3.2.0] - 2026-10-28

Groundwork for self-hosting, plus join requests, postprocessing pipelines, activity tracking, and preferences. Exact shapes are in the OpenAPI document.

### Upgrading from 3.1.0

- Operators: settings are explicit, given one way each, and checked at startup. Required: `DB_SERVER`, `DB_USERNAME`, `DB_DATABASE`, `PGDB_PW`, `CRUCIBLE_SECRET_KEY`. Printing, ingestion, and proposal sync need `PRINTING_ENABLED`, `INGESTION_ENABLED`, `PROPOSAL_SYNC_ENABLED`. `CLIENT_SECRET` is now `ORCID_CLIENT_SECRET`. The container listens on `PORT`.
- Database: migrations `5582366c0eb4`, `d7b51bd885fc`, `b644cf2e7240` (then `migrations/data/20261014_backfill_activity_timestamps.py --commit`), `aa8eb05c643d`, `c3f1d29a7b64`, `5be2f0c8d4a1`, `9d41c6a2e7f3`, `b8f2d6e41c07`, applied by `python -m app.cli db upgrade`.
- Clients: `GET /users/search` returns `{limit, items}`; plan multipart parts from `part_size`; filenames are unique per dataset; timestamps are UTC with `Z`; see Removed.

### Added

- Batch lookup by repeatable `mfid` on dataset, sample, project, and instrument lists, and by `unique_id` and `username` on `GET /users`.
- `affiliation=member` on lists, search, and facets.
- Join requests: `/projects/{project_ref}/join_requests`, `/join_requests`, review by project editors.
- Postprocessing pipelines: `GET /pipelines`, `POST /datasets/{dataset_mfid}/postprocess`, `/postprocessing_runs`.
- Activity tracking: `last_active_at`, `last_used_at`, `last_activity_at`, with sorting and filters.
- `/account/preferences` and `/account/recent-resources`.
- Caller capabilities on members, grants, and resources (`can_remove`, `assignable_roles`, `can_view_access`, and others).
- `GET /print/printers` with online status.
- Self-hosting: `python -m app.cli db upgrade`, `python -m app.cli admin create`, and a Docker Compose bundle with an optional Hub (`deploy/compose/`).

### Changed

- Settings are read once at startup with pydantic-settings, from `NAME`, `NAME_FILE`, the secrets directory, or `NAME_VERSION`.
- Foundry hosts, buckets, and Secret Manager paths are no longer built in; `RECORD_BUCKET` names the record bucket.
- Disabled features answer 501 `feature_disabled`; no upload bucket answers 501 `storage_not_configured`.
- Workers read every needed secret before serving and refuse to start if one fails.
- The image listens on `PORT` with `WEB_CONCURRENCY` workers and `--timeout 60`.
- `GET /health/ready` accepts a schema ahead of the build and reports `schema_state`.
- `POST /files/{file_id}/ingest` answers 503 `ingestion_unavailable` when the broker is down.
- One rule for granting access: up to your own role; ownership moves only through `transfer_ownership`.
- Access lists are readable by anyone with a non-public role on the resource.
- Filenames are unique within a dataset (409 `filename_exists`); non-GCS filenames must be canonical paths.
- Multipart part size depends on the file (8 to 64 MiB).
- Datasets and samples link to projects and instruments by MFID only.
- Records pending deletion: lookups work, lists hide them, writes return 409 `pending_deletion`.
- Timestamps are UTC; PATCH rejects `null` for required fields; lineage rejects self-links and cycles.
- Faster owner filters, graphs, and project and instrument deletion.

### Deprecated

- `POST /users/resolve`, the `unique_id` filter on datasets and samples, and `GET /users/{user_ref}/apikey/verify` (with a `Deprecation` header).
- `POST /access_groups/{group_name}/join` and `GET /account/join_requests`: use the join request routes.
- The per-pipeline dataset processing routes: use `POST /datasets/{dataset_mfid}/postprocess`.

### Removed

- `GET` and `PATCH /users/me` (use `/account/profile`) and `GET /samples/{sample_mfid}/datasets`.
- Nine legacy graph routes (use `/resources/{resource_mfid}/graph`, `/entity_graph_cte/`, or `/project_graph/`).
- `POST /extract_metadata`, `requirements.txt`, `GCS_SECRET_STORE`, and `CLIENT_SECRET`.

### Fixed

- Renaming a project returned 500.
- Moving a record to another project deleted its shares.
- Races around dataset deletion, concurrent metadata writes, and deleted projects or instruments.
- Several 500s on join requests, linking, and key verification; invalid JSON bodies return 422.
- `If-Match` accepts weak ETags (Cloudflare no longer causes 412).
- Staging wrote record files to the production bucket.

### Security

- Dependency upgrades; python-jose replaced by joserfc.
- `POST /extract_metadata` allowed server-side requests to any URL; removed.
- Legacy processing routes now require contributor access.
- Project roles can no longer be granted through resource grants.
- Legacy ORCID sign-in returns only to local paths.
- Storage errors no longer expose bucket URLs or service-account emails.

## [3.1.0] - 2026-10-13

### Added

- Added file content replacement: `POST /files/{file_mfid}/upload/multipart/initiate` starts a multipart replace of an existing GCS file (EDIT on its dataset, optional `If-Match` with the file's ETag or `*`, optional `Idempotency-Key`); parts, status, abort, and completion use the dataset's existing multipart routes, and completion returns the same file record with new content. A stale `If-Match` returns 412 `etag_mismatch`, a concurrent replace 409 `replace_in_progress`, a change during the upload 409 `file_changed`, and catalog-only records 400. Replaced legacy files move to the `{dataset_mfid}/_files/{upload_id}` layout. The previous object is retired by setting its `customTime`, and a bucket lifecycle rule deletes it after seven days. Requires migration `f3b7c2a91d04`.
- Added `etag` to file responses and the `ETag` header to `GET /files/{file_id}`, derived from the stored path, generation, SHA-256, and size; renaming a file does not change it.
- Added `POST /account/apikey/regenerate` and the administrator route `POST /users/{user_ref}/apikey/regenerate`, which issue a new API key, revoke the previous one, and return the new key once.
- Added an optional `max_age` parameter to `GET /auth/hub/login`, forwarded to ORCID (`0` also sends `prompt=login`) so the Hub can force a fresh ORCID sign-in. The ORCID `auth_time` is recorded on Hub login codes and token families (migration `d94e1f2a7b05`).
- Ingestion queue messages now include `file_name`, the file record's display filename, so consumers no longer depend on the object key for names or types.
- Added a separate signed XML multipart upload API (`/datasets/{dataset_mfid}/upload/multipart/...`) with synchronous initiation and completion, bounded per-part URL authorization, resumable status, idempotent initiation and cancellation, and per-part and whole-object CRC32C verification. The API performs all storage calls inside the request, and a bucket lifecycle rule cleans abandoned uploads. New initiation defaults to disabled; legacy upload contracts remain supported. The completion SHA-256 is recorded with a null verification timestamp and excluded from trusted deduplication. Dedicated-bucket downloads and ingestion require server-recorded generations; file identity edits invalidate trusted checksum metadata. Multipart sessions and file verification metadata are stored in nullable columns on existing tables, and legacy completion is guarded against multipart files. Added a resumable reference client and operator guide.
- Added `resource_mfid` to `TransferOwnershipRead`, `DeletionRequestRead`, and `DeletionPreviewRead`, and to the `deletion_request` field of dataset, sample, instrument, and project detail responses. The values mirror the existing `resource_id` fields, which now document the `_mfid` form as preferred. `DeletionAuditLogRead.resource_id` keeps its current shape.
- Added `dataset_mfid` and `file_mfid` filtering to `GET /ingestion_requests`, accepting the same MFID values as the existing `dataset_id` and `file_id` parameters, which remain as deprecated aliases. Passing a file filter together with a dataset filter selects by file, as before. The single-request path parameter is now documented as `{request_id}` in OpenAPI (URLs unchanged); regenerated OpenAPI operationIds for `GET/PATCH /ingestion_requests/{request_id}` change accordingly. See `docs/remote_file_records.md` for the deferred file-identifier naming.
- Added slug and username resolution to identifier path segments. `{project_ref}` and `{instrument_ref}` accept the MFID or the case-insensitive slug, `{user_ref}` accepts an ORCID, service-account MFID, or username, and `{service_account_ref}` accepts the service-account MFID or username. Applies to every `/instruments/{instrument_ref}/...`, `/users/{user_ref}/...`, `/service_accounts/{service_account_ref}/...`, and `/projects/{project_ref}/users/{user_ref}` route. MFID and ORCID requests behave as before. Each path parameter now documents the forms it accepts in OpenAPI. See `docs/resource_identifier_routes.md`.
- Added `instrument_id` filtering to `GET /datasets` and `GET /datasets/facets`, combinable with a matching `instrument_mfid` (422 if they disagree, 404 for an unknown slug).
- Added `project_mfid` to the `POST /resources/{mfid}/project` body as an alternative or agreeing pair with `project_id`, and `resource_mfid`, `previous_project_mfid`, and `new_project_mfid` to its response.
- Added `dataset_mfid` to thumbnail responses, and `dataset_mfid` and `sample_mfid` to the `POST /datasets/{dataset_mfid}/samples/{sample_mfid}` response.
- `GET /instruments/{instrument_ref}` requested by slug now returns `Content-Location` with the MFID route.
- Added `sort=project_id|title|created|updated` to `GET /projects` and `sort=instrument_id|name|created|updated` to `GET /instruments`, with `direction=asc|desc` and signed cursors bound to the sort. Omitting `sort` keeps each collection's existing order.
- Added the caller's `role` to `GET /projects` and project singleton items (project membership role) and to `GET /instruments` and instrument singleton items (effective role on the instrument record). Previously `role` was always null on these routes.
- Added repeatable `member_ref` and `member_role` filters to `GET /projects` for membership-only listings. `member_ref` accepts any user reference with AND semantics and the same selection rule as `accessible_to_user`; `member_role` restricts the matched roles.
- Added authenticated `POST /print/barcode` for publishing MQTT barcode print jobs and waiting briefly for a print result, moving the MQTT broker credential server-side instead of per-lab-machine `.env` files. Responds 200 with a `status` of `ok`, `error`, or `timeout`, and an optional `detail` noting the requested printer's online status, read from its retained MQTT status heartbeat, when a job doesn't succeed.
- Added `user_capabilities` to user responses, populated for singleton and exact lookups with caller-relative `can_view_private`, `can_edit_profile`, `can_manage_api_key`, and `can_change_platform_role` flags.
- Added the platform-admin directory to broad `GET /users` listings: administrators receive `UserRead` items with email and platform roles across the full directory, while non-administrators keep the group-scoped public-safe listing.
- Added sorting, filtering, and pagination parity to `GET /users`: `sort=name|username|unique_id|email` (email administrator only) with `direction=asc|desc`, `include_total`, signed opaque cursor pagination with `next_cursor` alongside the existing offset, declared `first_name`/`last_name` filters, a `q` substring search with repeatable `search_fields` to choose the searched fields (email administrator only), and repeatable administrator-only `platform_role` filtering.
- Added human platform-role management through `PATCH /users/{user_ref}/platform_role` with `none`, `contributor`, and `admin` values, guarded against service-account callers, self-changes, service-account targets (409 pointing at the service-account route), and demoting the last human platform administrator (409, checked with every human administrator row locked).
- Added administrator-only `DELETE /users/{user_ref}/apikey`, revoking every API key the user holds and invalidating the revoked keys in the principal cache.
- Added non-secret `api_key_status` to the singleton and exact platform-admin view of a user, mirroring the service-account detail response.
- Added the target user's standing `role` in each project's access group to `GET /users/{user_ref}/projects` items.
- Added `can_manage_users` to `GET /account/profile` capabilities, true for platform administrators.
- Added the `GET /projects` collection contract to `GET /users/{user_ref}/projects`: `sort=project_id|title|created|updated` with `direction=asc|desc`, signed cursor pagination with `next_cursor` alongside the existing offset, `include_total`, `include_metadata`, and a repeatable `role` filter on the target user's role. Defaults are unchanged: `project_id` ascending order and an exact `total` unless `include_total=false`. Unknown query parameters now return 422.
- Added permanent deletion of empty projects and instruments through both the reviewed request workflow (admin on the resource may request) and the direct forced path (owner or platform admin). A project or instrument with assigned datasets or samples is rejected with 409 and a structured `blocking` count detail, checked at request creation, at approval with the row locked inside the transaction, and at forced deletion.
- Added a preview-and-confirm flow to `DELETE /resources/{resource_mfid}?force=true` for projects and instruments: without `confirm=true` it returns a `DeletionPreviewRead` describing blockers and what would be removed (group memberships, service-account bindings, join requests, cross-resource grants) and deletes nothing. Datasets and samples keep immediate forced deletion.
- Added a `preview` field to project and instrument deletion-request responses describing what the deletion removes or why it is blocked.
- Added `can_delete` to resource capabilities, true for projects and instruments when the caller may request or force deletion and the resource is empty; false for datasets and samples.
- Project deletion now removes the project access group with its memberships, legacy UserProjectLink rows, join requests, and the group's grants on other resources; instrument deletion removes the operator group with its service-account bindings and grants. Service-account User rows survive.
- Project and instrument deletions now write a `DeletionAuditLog` row on both approval and forced paths and schedule a final GCS record write with the removed-grants summary.
- While a project or instrument has a pending or approved deletion request it is hidden from project and instrument list and search endpoints, and new assignments (datasets, samples, instrument binding, project reassignment, member additions) are rejected with 409.
- Added `deletion_request` fields to project and instrument singleton responses so clients can see an active deletion request, mirroring dataset and sample details.
- Added `include_members=true` to `GET /instruments/{instrument_ref}` and the exact `GET /instruments?instrument_id=` lookup, returning the people and projects holding a role on the instrument record to callers with a role on it and to platform administrators.
- Added `affiliation=maintainer` to `GET /instruments` and `GET /instruments/search` for instruments where the caller holds editor or admin.
- Instrument audit records now include `instrument_id`, `location`, `description`, `instrument_type`, and `status`, and lifecycle status changes write an audit record.
- Added pinned Google Secret Manager references for the Hub client and ORCID credentials, environment-specific deployment settings, and the `HUB_AUTH_ENABLED` activation flag.
- Added `scripts/cleanup_hub_auth.py` (dry-run by default) and hourly Hub authentication cleanup CronJobs for staging and main. Cloud Build deploys them with the API image SHA and preserves their suspend state; both are active. Cleanup error logs are limited to exception types.
- Added concurrent expiry indexes for Hub login transactions, handoff codes, access tokens, and token families.
- Documented Hub logout revocation, rotated-token support, session isolation, and Hub session cleanup requirements in OpenAPI and the login guide.
- Added separate ORCID-backed Hub sign-in, one-use code exchange, short-lived Hub access tokens, and authenticated refresh and revoke routes. Existing API keys remain supported.
- Added authorization-filtered `GET /embeddings` listing with signed cursor pagination, compatible offsets, optional exact totals, and exact ID, resource, chunk-index, and model filters.
- Added a `resource_embedding` table with IVFFlat cosine indexing for storing 768-dimensional, model-labeled text chunks linked to canonical resource MFIDs, plus authenticated `POST /embeddings/search` nearest-neighbor search with resource access filtering.
- Added human-requester deletion history, deterministic cursor pagination, direction and project/resource filters, canonical project MFID snapshots, and public-safe requester and reviewer summaries to deletion audit reads while retaining administrator-wide history, offset pagination, and stable ID fields. Service accounts cannot read deletion audit history.
- Added case-insensitive `resource_name`, `project_id`, `requester_name`, and semantic `status` sorting to deletion-request collections with nulls-last keyset pagination.
- Added nullable public requester and reviewer identity summaries to deletion-request responses while retaining their stable ID fields.
- Added request-time direction and opaque continuation cursors to deletion-request collections while retaining offset pagination and newest-first defaults.
- Added canonical `project_mfid` filtering and response fields to deletion-request collections.
- Added `accessible`, `submitted`, and `reviewable` scopes to `GET /deletion_requests` and caller-specific `can_review` capabilities to deletion-request responses.
- Added optional `Crucible-Privilege-Mode: normal|elevated` selection to authenticated routes, applied-mode and request-ID response headers, account authorization metadata, and structured elevated-request audit logs.
- Added authorization-filtered per-node graph expansion availability for upstream lineage, downstream lineage, and sample-dataset associations.
- Added bounded, authorization-filtered `GET /resources/{resource_mfid}/graph` traversal with typed sample and dataset nodes, typed lineage and association edges, persisted relationship types, deterministic ordering, depth and direction controls, completeness metadata, and online reverse-link indexes.
- Added human-platform-administrator-only `PATCH /service_accounts/{service_account_ref}` for changing a service account's platform role to `none`, `contributor`, or `admin`.
- Added optional `is_service_account` filtering to `GET /users/search` for public-safe person and service-account discovery.
- Added account-level workflow capabilities to `GET /account/profile` and administrator-only `GET /service_accounts` collection and detail routes with platform roles and non-secret API-key status.
- Added authorization-scoped `GET /datasets/facets` and `GET /samples/facets` endpoints with exact stored-value buckets, explicit null buckets, resolved owner/project/instrument references, and opaque bucket pagination. Dataset and sample collections now expose matching field-specific null filters.
- Dataset and sample facet endpoints now return canonical bucket labels and support deterministic raw-value, label, or count ordering through `sort=value|label|count` and `direction=asc|desc`, with stable ties and null buckets last.
- Public-safe user representations now include an `is_service_account` discriminator so clients can distinguish service identities from people without inferring account type from identifier format.
- Dataset, sample, instrument, and project collections and search endpoints now support repeatable `affiliation=owner` filtering based on authoritative owner permissions.
- Dataset, sample, and instrument collections and search endpoints now accept `owner_id` as the preferred exact human-or-service-account filter while retaining their existing owner filters as deprecated aliases.
- Dataset, sample, instrument, and project collections now accept `include_total` to explicitly request or suppress exact authorization-filtered counts. Omitting it preserves each endpoint's existing count behavior.
- Dataset and sample collections now support deterministic `sort=created|updated|name` with `direction=asc|desc`, timezone-aware time filters, and signed opaque continuation cursors.
- Dataset and sample collections now accept `anchor_mfid` to start an inclusive page at a resource within the authorized, filtered, and ordered collection.
- Project and instrument collections now support opaque continuation cursors over their existing deterministic orders while preserving offset pagination and no-cursor behavior.
- Dataset and sample creation now accept either `project_id` or `project_mfid`, or a matching pair. Existing `project_id` requests remain supported with unchanged authorization and error behavior.
- Dataset creation now accepts either `instrument_id` or `instrument_mfid`, or a matching pair. Existing `instrument_id` and legacy `instrument_name` requests remain supported.
- Added `project_id` or `project_mfid` and optional `project_scope=assigned|shared|all` filters to dataset and sample search. Existing `project_id` searches remain assigned-only by default, and filtered results include `project_relation` metadata.
- Added explicit `project_id` or `project_mfid` and optional `project_scope=assigned|shared|all` filters to dataset and sample collections. Matching slug and MFID pairs are accepted, conflicting pairs return 422, and filtered responses include additive `project_relation` metadata.
- Added fixed `image/jpeg` MIME metadata to thumbnail responses and documented the bulk first-thumbnail response schema in OpenAPI.
- Added `PATCH /datasets/{dataset_mfid}/thumbnails/{thumbnail_id}` for authorized thumbnail renaming and image replacement while preserving thumbnail identity and ordering.
- Added thumbnail IDs to bulk first-thumbnail responses so clients can target modification or deletion routes.
- Added a concurrent database index supporting dataset-scoped thumbnail listing, selection, and deletion.
- Added `GET /instruments/{instrument_ref}/service_accounts` for authorized administrators to inspect instrument bindings.
- Added a server warning when an unbound service account successfully creates a dataset for a registered instrument. Enforcement remains deferred.
- Added optional caller-specific `capabilities` to project and instrument responses, including the highest non-owner role the caller may grant. Capabilities are populated for singleton, exact-slug, create, update, and instrument-status responses, and remain null on general collection and search results.
- Added an explicit optional `instrument_mfid` filter to `GET /datasets` for stable instrument-scoped dataset listing.
- Added optional relationship filters: `sample_mfid` on `GET /datasets` and `dataset_mfid` on `GET /samples`. The existing nested relationship routes remain compatible but are deprecated.
- Added caller-specific capabilities to dataset and sample detail responses. Generic resource detail responses now populate capabilities consistently for datasets, samples, projects, and instruments.
- Added nullable `instrument` and `project` identity references to dataset response models. Existing flat `instrument_id`, `instrument_name`, and `project_id` fields remain available for compatibility.
- Added a nullable `project` identity reference to sample response models. The existing flat `project_id` field remains available for compatibility.
- Added `include_datasets=false` to singleton sample and generic resource reads so clients can omit the legacy embedded dataset collection. `include_links` and `GET /datasets?sample_mfid=...` are the preferred relationship interfaces.
- Added `disposition=attachment|inline` to `GET /files/{file_id}/download_link` and `GET /datasets/{dataset_mfid}/download_links`. `attachment` (the default) sets `Content-Disposition: attachment` from the record filename and leaves the stored content type unchanged. `inline` sets `Content-Disposition: inline` with the content type guessed from the filename when recognized, except HTML, XHTML, SVG, XML, and XSL types (including any `+xml` subtype), which are always served as attachments. Any other value returns 422.

### Changed

- Enabled Hub sign-in on production. The API load balancers now accept only the crucible.lbl.gov proxy, which reaches the API over internal load balancers and rate-limits the Hub authentication routes; clients using `https://crucible.lbl.gov/api/v3` are unaffected.
- Production enables signed multipart uploads into `mf-storage-prod` (`MULTIPART_UPLOAD_ENABLED`, `MULTIPART_UPLOAD_BUCKET`, `MULTIPART_UPLOAD_SIGNER` = `crucible-mpu-signer-prod`, `MULTIPART_UPLOAD_PROJECT`). See `docs/archive/release_2026-10_staging_to_main.md`.
- Multipart upload initiation with an existing filename now returns a structured 409 `{"code": "filename_exists", "file_mfid", "etag", "message": "Filename already exists"}` instead of a plain string, so clients can offer a replace.
- Uploads now go to one bucket per environment, set by `UPLOAD_BUCKET` (default `mf-storage-prod`): legacy and multipart uploads share it, and `MULTIPART_UPLOAD_BUCKET` must equal it when multipart is enabled. Staging now writes to `mf-storage-staging` and keeps reading existing records from `mf-storage-prod` through the new optional `STORAGE_READ_BUCKETS`. Production configuration is unchanged. Ingestion consumers must mount and resolve the environment bucket.
- Platform contributors and administrators, human or service account, may create datasets and samples in any project, owned by themselves or by any registered identity, without project membership (`POST /datasets`, `POST /samples`). Other callers may create only records they own and still need contributor-or-above standing in the target project; that 403 now names the caller (`Caller '<id>' must be contributor or above in project '<project>' to create there`). A non-contributor naming another owner now gets 403 `Only platform contributors and administrators may create a dataset/sample on behalf of another user` whether or not a project is supplied, instead of 400 without a project.
- Download links now set `Content-Disposition` from the record filename and default to `attachment`, keeping legacy downloads unchanged and making multipart downloads save with the record name instead of a guessed type. The previous `inline`-by-default behavior with filename-guessed content type is available by passing `?disposition=inline`.
- New multipart upload objects are stored at `{dataset_mfid}/_files/{upload_id}` in the multipart bucket instead of `uploads/{dataset_mfid}/{upload_id}/content`. Legacy upload routes reject filenames whose first segment is `_files` with 400, and the legacy parallel upload token can no longer reach `{dataset_mfid}/_files/`.
- Renamed OpenAPI path parameters to match what they accept; request URLs are unchanged: `{dsid}`, `{dataset_id}`, `{parent_dataset_id}`, and `{child_dataset_id}` to `_mfid` names; `{sample_id}`, `{parent_sample_id}`, and `{child_sample_id}` to `_mfid` names; `{resource_id}` and `{unique_id}` under `/resources` to `{mfid}`; `{entity_id}` to `{entity_mfid}`; `{instrument_mfid}` to `{instrument_ref}`; `{user_id}` and `{orcid}` under `/users` and project membership to `{user_ref}`; `{unique_id}` and `{sa_unique_id}` for service accounts to `{service_account_ref}`; and `/project_graph/{project_id}` to `{project_ref}`. Clients generated from OpenAPI see new argument names.
- `PUT` and `DELETE /resources/{mfid}/access/projects/{project_ref}` now accept a project MFID. They previously accepted only the slug and returned 404 for an MFID.
- `POST /access_groups/{group_name}/join` and the `group_name` filter on `GET /join_requests` now accept a project MFID, and join-request responses return the project's stored slug.
- `POST /service_accounts` now rejects a supplied `unique_id` that is not a 26-character MFID (422), or that is already used by a user, resource, or access group (409). Previously any unused string was accepted and only other users were checked.
- An unknown `instrument_id` in `POST /datasets` or `PUT /datasets/{dataset_mfid}/instrument` now returns 404, matching an unknown `instrument_mfid`. It previously returned 400. An unregistered `instrument_name` still returns 400.
- `POST /resources/{mfid}/project` now stores and returns the target project's slug with its stored casing.
- `UserRead` now exposes `platform_role` to the user themselves and to platform administrators.
- `GET /users/{user_ref}/projects` is now available to callers with `platform_role` `contributor` or `admin`, including unbound service accounts, matching the authority for `accessible_to_user`. Instrument-group membership no longer grants access, and the reduced `ProjectMinimalRead` projection for instrument-group members is removed; every authorized caller receives `ProjectWithLead`.
- Project slugs are now matched case-insensitively in `GET /projects?project_id=`, the `GET /projects/{project_id}` compatibility alias, project filters, and project references in other routes, matching instrument slugs. Creating or renaming a project to a slug that differs from another only by case returns 409. Migration `b7e2d9c4a1f3` adds case-insensitive unique indexes on `project.project_id` and `instrument.instrument_id`; `migrations/data/20261005_audit_case_insensitive_slugs.py` audits for conflicting slugs first.
- Dataset responses now resolve `instrument_name` from the assigned instrument through `instrument_mfid`, so instrument renames are reflected immediately. Datasets without a registered instrument keep their stored label. Generic dataset PATCH accepts either the stored label or the current name as the unchanged value.
- Deprecated the `instrument_name` lookup on `POST /datasets` and the `instrument_name` filter on `GET /datasets`. The filter now matches the displayed name. Use `instrument_id` or `instrument_mfid`.
- `project_id` no longer has to differ from instrument display names.
- Instrument creation no longer grants the instrument operator group `editor` on the instrument record. `migrations/data/20261005_remove_instrument_group_record_grants.py` removes the grant from existing instruments.
- Deprecated `POST /users/{user_ref}/access_groups/{group_name}` now rejects human users for instrument groups with 409. Instrument groups hold service accounts only.
- Production readiness now expects database revision `f3b7c2a91d04`.
- `GET /ingestion_requests` now returns the authorization-filtered collection for any caller with viewer access to the parent datasets; non-administrators no longer need to supply a dataset or file filter.
- Deletion-request responses now require caller capabilities, statuses and review decisions use documented enums, and collection ordering uses descending request time and request ID.
- Authenticated responses now use private caching, and elevated responses use `Cache-Control: private, no-store`. Omitted privilege mode preserves existing platform-administrator behavior.
- Added `platform_role=contributor` for platform-wide read and create access without administrator authority. New service accounts receive this role by default and may use `accessible_to_user` for project, sample, and dataset collections. `is_service_account` remains an identity discriminator, and non-admin service accounts are capped at contributor even when an ACL or group standing would otherwise grant a higher role.
- Removed legacy group-based administrator and resource-permission fallbacks. Platform administration now requires `platform_role=admin`, and project and instrument authorization now requires canonical resource ACLs.
- Project membership routes now reject editor, admin, and owner roles for non-admin service accounts instead of storing roles that their authorization ceiling cannot use.
- API responses containing API keys now send `Cache-Control: no-store` on account, administrator, service-account creation, and key-rotation routes.
- Initial metadata creation, associated-file creation, upload initiation and completion, keyword association, ingestion-request creation, and same-project resource linking now require contributor access. Repeated associated-file creation returns the existing record without updating it.
- Associated-file creation now accepts `storage_path` for non-GCS catalog-only files so their location can be registered atomically.
- Dataset, sample, instrument, and project collection, search, and singleton queries now reject unknown parameters with 422. The generic resource singleton follows the same rule. Previously working exact dataset, sample, and instrument filters remain explicit and deprecated where appropriate.
- Dataset and sample pagination preserves the legacy behavior in which cursor takes precedence when cursor and offset are supplied together.
- Signed continuation cursors now use a compact internal Protobuf payload containing only page position. Request filters, ordering, resource type, and caller identity remain bound through the HMAC signature without being exposed in the token.
- API-owned resource creation and modification timestamps now use timezone-aware database columns, canonical UTC `Z` responses, database-generated values, immutable creation times, and automatically advanced modification times. Migration revision `8c4f2a1d7e60` converts approved legacy formats using the documented Pacific-time policy, converts empty and `NaN` sentinels to null, and rejects unsupported values. Revision `3f2b6a9c1d84` adds database enforcement. The producer-supplied dataset `timestamp` field is unchanged.
- Deployment readiness now reports degraded status when the connected database revision differs from `EXPECTED_DB_REVISIONS`.
- Trigram searches now normalize bounded input, treat prefix wildcard characters literally, bind the request-local similarity threshold, and use canonical unique IDs as deterministic relevance tie-breakers.
- Dataset, sample, instrument, and generic resource singleton GETs now resolve the public-safe owner object by default. Pass `include_owner=false` to omit it. Collection and search expansion remains opt-in.
- Large bulk first-thumbnail lookups now emit a structured operator warning above a configurable threshold without rejecting the request, and duplicate identifiers are removed before querying.
- Thumbnail uploads now release their database connection during image processing and recheck edit authorization before writing.
- Concurrent thumbnail uploads to the same dataset now serialize their dataset-scoped idempotency check, preventing identical requests from creating duplicate rows.
- Deletion-request and join-request collections now resolve project information in their page queries instead of issuing per-item queries. File detail responses reuse the already authorized dataset instead of lazily loading it again.
- Project membership now follows a strict hierarchy: editors manage contributor and viewer roles, admins manage editor and below, and owners manage admin and below. Project capabilities report the corresponding lower `max_grant_role`.
- Canonical and generic resource detail reads now share service loaders. `GET /resources/{mfid}` mirrors canonical authorization semantics and avoids unnecessary deletion-request work for projects and instruments.
- Instrument display names now preserve caller-supplied casing instead of being forced to lowercase.
- Instrument collection filters and dataset assignment by `instrument_id` now resolve case-insensitively.
- Instrument search accepts an optional `status` filter with `active`, `maintenance`, and `decommissioned` values. Omitting it preserves the existing all-status search behavior.
- Project membership mutation routes now accept named roles (`viewer`, `contributor`, `editor`, `admin`, and `owner`) instead of integer enum values. `owner` remains rejected with 409 and requires the ownership-transfer route.
- Service accounts may no longer register instruments, including when they hold platform-admin status. Human platform administrators may continue registering an instrument for another identity.

### Deprecated

- Reading an existing API key through `GET /account/apikey` and `POST /users/{user_ref}/apikey`. Both still work for API-key callers and return `Deprecation: @1791763200`; use the regenerate routes, which keep working once keys are stored hashed.
- The `email` and `username` query parameters on `POST` and `DELETE /projects/{project_ref}/users/{user_ref}`. Put the username in the path instead.
- Email in `{user_ref}` path segments. It still resolves, but emails in URLs are written to access logs; use the ORCID, MFID, or username.
- `GET /users/by-username/{username}`. Use `GET /users/{user_ref}`.
- `ThumbnailRead.dataset_id` (internal integer key) in favor of `dataset_mfid`, and `dataset_id` and `sample_id` on the dataset-sample link response in favor of `dataset_mfid` and `sample_mfid`.
- The `resource_id` fields on `TransferOwnershipRead`, `DeletionRequestRead`, and `DeletionPreviewRead`, and on dataset, sample, instrument, and project detail `deletion_request` objects, in favor of the new `resource_mfid` twin. Both fields are returned with identical values.
- The `dataset_id` and `file_id` filters on `GET /ingestion_requests` in favor of `dataset_mfid` and `file_mfid`. Both accept the same MFID values.
- Undeclared `GET /users` query parameters are now ignored instead of being applied as user-attribute filters. Affected responses carry `Deprecation: @1799280000` and name the ignored parameters in the server log; the parameters will be rejected with 422 at that announced date. No `Sunset` header is sent.

### Security

- GCS file downloads (`GET /files/{file_id}/download_link`, `GET /datasets/{dataset_mfid}/download_links`) and ingestion requests now serve only objects in an allowed bucket (`UPLOAD_BUCKET`, `MULTIPART_UPLOAD_BUCKET`, or `STORAGE_READ_BUCKETS`) under the file's own dataset (`{dataset_mfid}/...`). Previously a caller with EDIT on a dataset could point a file record's `storage_path` at any object or bucket in the project through `PATCH /files/{file_id}` and download it. A record outside the rule returns 409 with `{"detail": {"code": "storage_location_invalid", "reason": ..., "message": "File storage location is not valid: <reason>"}}` and is `null` in bulk links. A read-only audit (`migrations/data/20261013_audit_file_storage_paths.py`) found no production record falls outside the rule; the 229 staging test records under the retired `uploads/` multipart layout now return 409. A multipart object without a recorded generation now returns 409 instead of 403 on download and ingestion.
- `PATCH /files/{file_id}` returns 422 when it would set a GCS file's `storage_path`, switch a record with a path to the `gcs` backend, or change a GCS file's `size` or `sha256_hash`. Echoing current values, clearing the path, and all edits to non-GCS catalog records are unchanged.
- The access token returned by `POST /datasets/{dataset_mfid}/upload/initiate/multipart` is now downscoped with a Credential Access Boundary to objects under `{dataset_mfid}/` in the upload bucket (`roles/storage.objectAdmin` within that prefix). Parallel uploads, overwrites of the dataset's own files, and reading them back keep working; the token can no longer read, write, delete, or list objects of other datasets or multipart objects under `{dataset_mfid}/_files/`. The response shape is unchanged. Minting now calls Google STS, so the API needs egress to `sts.googleapis.com`; if the exchange fails the route returns 503 and never falls back to the broad token. Setting `LEGACY_UPLOAD_TOKEN_DOWNSCOPE=false` restores the previous service-account token as an emergency rollback.
- Hub sessions can no longer read existing API keys: `GET /account/apikey` returns 403 `api_key_read_not_allowed`, and `POST /users/{user_ref}/apikey` returns 409 `api_key_exists` instead of the existing key.
- Creating an API key from a Hub session (regenerate routes, `POST /users/{user_ref}/apikey`, `POST /service_accounts`, `POST /service_accounts/{service_account_ref}/rotate_key`) requires an ORCID sign-in within the last 600 seconds, otherwise the API returns the RFC 9470 step-up challenge (401, `WWW-Authenticate: Bearer error="insufficient_user_authentication"`). API-key callers are unaffected.
- Hub sessions default to normal privilege mode when `Crucible-Privilege-Mode` is omitted; API keys keep the elevated compatibility default for administrators.
- `HUB_AUTH_ENABLED` now defaults to `false` when unset.
- Hub authentication logs redact validation failures and unexpected errors, and every Hub authentication response sends `Cache-Control: no-store`.
- `HUB_AUTH_CALLBACK_URI` accepts a comma-separated list of exact Hub callbacks; every entry must be HTTPS or an HTTP loopback address. Staging now enables Hub sign-in in its checked-in configuration with the local development callback `http://localhost:3000/hub/auth/callback`.
- User email addresses are now unique, compared case-insensitively after trimming whitespace (migration `e5a1c8d93f27`, after auditing existing data with `migrations/data/20261012_audit_user_emails.py`). `PATCH /account/profile`, `PATCH /users/{user_ref}`, and `POST /users` return 409 without identifying the other account, so an address can no longer be claimed by a second account and redirect email-based member additions or access grants. Blank emails are stored as null. Emails remain optional and unverified.
- Username and email conflicts now return a structured 409 detail, `{"code": "already_in_use", "fields": [...], "message": ...}`, listing every conflicting field, instead of the plain string `Username already taken`. Clients that print `detail` still show the message.
- Non-administrators can no longer filter users by `platform_role`; the filter is administrator-only and other callers receive 403.
- Removed the generic `GET /users` loop that turned any undeclared query parameter matching a `User` attribute into a filter, which let callers probe arbitrary columns including internal ones.

### Fixed

- `GET /users/{user_ref}/projects` now hides projects with a pending or approved deletion request, matching `GET /projects`.
- Legacy upload initiation and `POST /datasets/{dataset_mfid}/files` no longer deduplicate against multipart files whose SHA-256 is an unverified client claim, and no longer return 500 when several files share a hash. Both, and legacy upload completion, now return 409 for a filename reserved by an active multipart upload instead of making that upload fail at publication.
- Part URLs within a multipart signing batch are signed concurrently.
- `POST /datasets` with an `instrument_name` shared by more than one instrument now returns 409 instead of a server error.
- Permanent dataset and sample deletion now removes associated resource embeddings instead of failing with a foreign-key violation.
- Escaped profile values in the legacy API-key page and removed dynamic values from its inline JavaScript.
- Disabled raw Uvicorn access logs while retaining API request logs without query strings.
- Deletion-request submitters can now read their own request detail without receiving deletion-review authority.
- Identical thumbnail images uploaded to different datasets now remain independently owned instead of moving an existing thumbnail between datasets.
- Thumbnail uploads now verify dataset edit access before decoding or processing image data.
- Thumbnail deletion now applies dataset edit authorization in its initial lookup, consistently returning 404 for absent or inaccessible datasets and avoiding a redundant permission query.
- Thumbnail uploads now strictly validate base64 input and return stable errors without exposing image-library exception details.
- Thumbnail normalization now enforces configurable 50 MiB and 50 megapixel source limits, applies EXIF orientation, uses the first animation frame, composites transparency onto white, and accepts common raster formats only.
- Dataset thumbnail lists are now ordered by thumbnail ID, matching the bulk endpoint's definition of the first thumbnail.
- Join-request review now locks the pending request during its state transition, and the database prevents concurrent duplicate pending requests for the same user and access group.
- Project results from `GET /resources/metadata/search` now resolve titles through the canonical project MFID instead of the legacy project slug.
- Instrument updates now reject explicit null values for required identifiers, names, and locations with 422 instead of failing during persistence.
- Repeating a project add-member request with the member's current role remains idempotent, while requesting a different role now returns 409 and directs the caller to the role-update route instead of silently ignoring the requested change.
