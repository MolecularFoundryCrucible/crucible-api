# Collection queries

This page describes the filtering, sorting, pagination and facet behavior that list routes share. The OpenAPI document defines each parameter.

## Validation

Dataset, sample, project and instrument collections, `GET /users/{user_ref}/projects`, the dataset, sample, project and instrument facet routes, the dataset, sample, project and instrument search routes, and singleton routes reject unknown query parameters with 422.

Repeated values of one filter use OR semantics unless stated otherwise; different filters combine with AND. Authorization and the exclusion of records pending deletion apply before pagination.

## Filters

These filters apply to the dataset, sample, project and instrument collections where each is declared.

### Combining filters

1. Different parameters combine with AND.
2. Repeated values of one parameter combine with OR when the parameter matches something a record has once: owner, lead, status, MFID, instrument, role, affiliation, and the faceted text fields listed below.
3. Within one field, its values and its `*_is_null=true` filter combine with OR: `measurement=XRD&measurement_is_null=true` matches XRD or no measurement. `*_is_null=false` keeps only records with a value.
4. Repeated values combine with AND when the parameter asks for a relationship a record can have with many users or projects at once: `member_ref`, `accessible_to_user`, `accessible_to_project`. Their descriptions say "every listed".
5. No parameter switches between AND and OR, and an OR across different parameters (owned by one user or with another as a member) cannot be expressed with filters.

### Filter reference


- `accessible_to_user` and `accessible_to_project` (at most 10 values each, AND semantics) keep records that every listed user or project can access. Ordinary callers may select only themselves and projects where they hold standing; platform contributors and administrators may select any user or project.
- `affiliation` relates each result to the caller: `owner`, `member` and, on datasets, `instrument`; `owner` on projects; `owner`, `maintainer` and `member` on instruments. `member` matches records reached through the caller's own grants, so records visible only because they are public, or only through instrument membership, are excluded; `instrument` matches datasets read as a member of their instrument. `affiliation` combines with the owner filter as an intersection: `affiliation=member&owner_ref=...` returns the records the caller reaches through their own grants that this owner holds.
- `mfid` (at most 100 values) selects records by MFID for batch lookups. MFIDs the caller cannot read, missing MFIDs and records pending deletion are omitted, and results keep the collection's order, so clients key them by MFID. On projects it finds projects the caller is not a member of; on instruments it searches every status unless `status` is given. On datasets and samples `unique_id` is a deprecated alias of `mfid` (header `Deprecation: @1792540800`); sending both returns 422.
- `owner_ref` (at most 10 values, OR semantics) selects records owned by any listed user, on datasets, samples, instruments, projects and their facet and search routes, project search and metadata search included. Each value is a `unique_id`, a linked ORCID, a username or an email, resolved by its form; an unknown user matches nothing. Deprecated single-value aliases: `owner_id`, `owner_orcid` on datasets and samples, `owner` on instruments.
- `project_id` and `project_mfid` select one project on datasets, samples, their facets and search routes; `project_scope=assigned|shared|all` (default `assigned`) chooses the relationship and requires one of them. Datasets also accept `instrument_id` and `instrument_mfid` (repeatable); with both, `instrument_mfid` must name the same single instrument.
- These text filters are repeatable (at most 50 values, OR semantics) on the collection and its facets: `measurement`, `data_format` and `session_name` on datasets, `sample_type` on samples, matched exactly; `instrument_type`, `location`, `manufacturer` and `status` on instruments, matched case-insensitively.
- `size_gte` and `size_lte` on datasets and their facets bound `size`, the total bytes of a dataset's files, inclusively. A dataset without files has a null size and matches neither.
- `visibility=all|public|private` restricts datasets and samples by public visibility.
- `creation_time_gte`, `creation_time_lte`, `modification_time_gte` and `modification_time_lte` on datasets, samples, projects, instruments and their facets are inclusive. A value without an offset is read as UTC. A lower bound after its upper bound returns 422.
- Every faceted field that can be empty has a `*_is_null` filter: `session_name_is_null`, `measurement_is_null`, `data_format_is_null`, `instrument_mfid_is_null` on datasets; `sample_type_is_null` on samples; `owner_is_null` (deprecated alias `owner_id_is_null`) and `project_mfid_is_null` on both; `instrument_type_is_null` and `manufacturer_is_null` on instruments; `lead_is_null` and `role_is_null` on projects. Omission does not constrain nullability, `true` adds records without a value, and `false` keeps only records with one.
- On projects, `lead_ref` (at most 10 values, OR semantics) selects projects led by any listed user, resolved like `owner_ref`, and `role` (OR semantics) keeps projects where the caller holds one of the listed roles; `role_is_null=true` matches projects the caller is not a member of.
- On projects, `member_ref` (at most 10 values, AND semantics) keeps projects where every listed user holds a membership; it accepts an ORCID, service-account MFID, username or email, follows the same selection rule as `accessible_to_user`, and excludes projects reached only through resource grants. `member_role` restricts those memberships to the listed roles and requires `member_ref`.
- Projects and instruments accept `active_since`. Activity is recorded at most hourly.
- Instruments default to `status=active` unless `status`, `instrument_id` or `mfid` is given.

`include_metadata`, `include_links`, `include_owner` and `include_members` change the representation only, never the rows or the cursor. `include_owner` defaults to true. `include_members` on a collection requires an exact `project_id` or `instrument_id`. Every item includes `role`: the caller's effective role on the record (for projects and instruments, their membership role). Public access is not a role, and bound instrument service accounts receive `null`. Items carry `capabilities` only on detail routes and `GET /resources/{mfid}`.

## Sorting

| Collection | `sort` values | Default order |
|---|---|---|
| `GET /datasets` | `created`, `updated`, `name`, `unique_id`, `measurement`, `session`, `data_format`, `project`, `instrument`, `owner`, `size` | `unique_id` descending |
| `GET /samples` | `created`, `updated`, `name`, `unique_id`, `sample_type`, `project`, `owner` | `unique_id` descending |
| `GET /projects`, `GET /users/{user_ref}/projects` | `project_id`, `title`, `created`, `updated`, `activity`, `lead`, `role` | `project_id` ascending, then `unique_id` ascending |
| `GET /instruments` | `instrument_id`, `name`, `created`, `updated`, `activity`, `location`, `owner`, `status` | `creation_time` descending, nulls last, then `unique_id` descending |
| `GET /users` | `name`, `username`, `unique_id`, `email`, `last_active` | `name` ascending |

`direction` is `asc` or `desc`. On datasets and samples it defaults to `desc`. On projects and instruments an explicit sort defaults to `desc` for `created`, `updated`, `activity` and `role` and to `asc` otherwise. On users it defaults to `asc`. `direction` without `sort` returns 422 on datasets, samples, projects and instruments.

Every order uses `unique_id` as the final tie-breaker and places null values last. `updated` uses `modification_time`, falling back to `creation_time`. `name` on datasets, samples and instruments, project `title`, `instrument_id`, the text field sorts (`measurement`, `session`, `data_format`, `sample_type`, `location`) and every user sort are case-insensitive; project `project_id` sorts by the stored slug. User `name`, `owner` and `lead` sort people by last name, then first name. `project` sorts by project title, falling back to project ID, and `instrument` by instrument name. `size` sorts by total file bytes. Instrument `status` follows the lifecycle: active, maintenance, decommissioned. Project `role` is the caller's role (on `GET /users/{user_ref}/projects`, that user's role), ordered owner, admin, editor, contributor, viewer in the default descending direction. `email` and `last_active` user sorts, and the `active_since`, `inactive_since` and `never_active` user filters, are restricted to platform administrators (403).

Mutable sorts are live views: an item can move between pages when its name or modification time changes during traversal. Clients restart pagination after a mutation.

## Pagination

Responses use the envelope `{total, limit, offset, items, next_cursor}`. A null `next_cursor` is the only end-of-collection signal.

| Pagination | Routes | `limit` default and maximum |
|---|---|---|
| Cursor, with `offset` accepted | `GET /datasets`, `GET /samples`, `GET /projects`, `GET /instruments`, `GET /users`, `GET /users/{user_ref}/projects`, `GET /join_requests`, `GET /deletion_requests`, `GET /deletion_audit`, `GET /embeddings` | 100, 1000 |
| Cursor only | `GET /account/apikeys`, `GET /account/sessions`, `GET /account/auth-events` and their `/users/{user_ref}/...` counterparts | 50, 200 |
| Cursor only | `GET /datasets/facets`, `GET /samples/facets`, `GET /projects/facets`, `GET /instruments/facets` | 100, 1000 |
| Cursor only | `GET /join_requests/facets` | 50, 200 |
| Offset only | `GET /files`, `GET /ingestion_requests`, `GET /postprocessing_runs`, `GET /service_accounts`, `GET /projects/{project_ref}/users`, `GET /datasets/{child_dataset_mfid}/parents`, `GET /datasets/{parent_dataset_mfid}/children`, `GET /samples/{child_sample_mfid}/parents`, `GET /samples/{parent_sample_mfid}/children` | 100, 1000 |
| One page, no continuation | `GET /datasets/search`, `GET /samples/search`, `GET /projects/search`, `GET /instruments/search`, `GET /users/search`, `GET /resources/metadata/search` | 20, 50 |

Search routes require `q` with at least one non-whitespace character.

Cursors are opaque and signed. A cursor is bound to the authenticated principal, the collection, the sort, the direction and the result filters; changing any of them returns 422. `limit`, the representation parameters and `include_total` may change between pages. Every page reapplies authorization. When both `cursor` and `offset` are sent, `cursor` takes precedence. Offset pagination on `/datasets` and `/samples` is deprecated. In the default order, dataset and sample routes also accept a bare MFID as a cursor, retained for older clients.

`include_total=true` computes an exact, authorization-filtered `total` and `false` omits it. When it is omitted, datasets and samples return `total` only on the first page (no cursor, `offset=0`), while projects, instruments, `GET /users` and `GET /users/{user_ref}/projects` always return it.

## Anchored pages

`GET /datasets` and `GET /samples` accept `anchor_mfid` to start an inclusive page at one record of the authorized, filtered and ordered collection.

- `anchor_mfid` cannot be combined with `cursor` or an explicit `offset` (422).
- A missing, unreadable, pending-deletion or filter-excluded anchor returns 404.
- The first item is the anchor and the page continues in the requested direction. The returned `next_cursor` is an ordinary cursor; do not resend the anchor with it.
- Two anchored requests with identical filters and opposite directions return both sides of a record; reverse one side and remove the duplicate anchor.

## Facets

Facet routes return authorization-filtered values and counts for one `field`. They do not return records, and they accept every filter of their collection.

| Route | `field` values |
|---|---|
| `GET /datasets/facets` | `session`, `measurement`, `data_format`, `owner`, `instrument`, `project` |
| `GET /samples/facets` | `sample_type`, `owner`, `project` |
| `GET /instruments/facets` | `instrument_type`, `location`, `manufacturer`, `owner`, `status` |
| `GET /projects/facets` | `lead`, `role` (the caller's role) |

A facet counts each value under every filter except the filters on its own field: its value filter, its `*_is_null` filter and any default, such as the instruments' `status=active` for `field=status`. This is disjunctive faceting: a facet lists the values its own filter can switch to. The project facet counts primary projects only, matching `project_scope=assigned`.

`facet_query` (1 to 200 characters) searches within the facet's values without changing their counts. It matches each value, its label and related identifiers (people by name, username and ORCID, projects by title and project ID, instruments by name and instrument ID) case-insensitively as a substring; every space-separated word must match, `%` and `_` are literal, and the null bucket is left out.

Each bucket has `value`, `count` and a canonical `label`. Text labels equal their stored values. Owner and lead labels use the nonblank full name, then username, then stable identifier; project labels the nonblank title, then project ID, then MFID; instrument labels the nonblank instrument name, then instrument ID, then MFID. Unresolved relationships use the raw stored value. The null bucket has a null label. Owner, lead, project and instrument buckets also include stable identifiers and public-safe references when available.

Facet routes accept `sort=value|label|count` (default `value`) and `direction=asc|desc` (default `asc`). Label ordering is case-insensitive. Label and count ties break by raw value ascending, and the null bucket always sorts last. A continuation request must resend the same field, filters, `facet_query`, sort and direction; `limit` may change. Facet pages are live views, so changes between requests can move buckets.

## Users

`GET /users` declares `unique_id`, `username`, `email`, `first_name`, `last_name`, `q`, `search_fields`, `permissive`, `is_service_account`, `pending`, `platform_role`, `active_since`, `inactive_since`, `never_active`, `include_total`, `limit`, `cursor`, `offset`, `sort` and `direction`.

- Exact `unique_id`, `username` and `email` filters search every user and return the same representation as `GET /users/{user_ref}`. `unique_id` and `username` are repeatable (at most 100 values each).
- Without an exact filter, platform administrators receive the full directory with email and platform roles; other callers receive public-safe profiles of users who share an access group with them.
- `first_name` and `last_name` are case-insensitive substrings with `permissive=true` (default) and exact otherwise. `permissive` does not affect the exact filters.
- `q` is a case-insensitive substring search over first name, last name, username, unique ID and, for platform administrators, email. Repeatable `search_fields` restricts `q` to the named fields and requires it.
- `platform_role`, `pending`, the activity filters and `email` in `search_fields` are restricted to platform administrators (403).

`user_capabilities` is set on `GET /users/{user_ref}` and every `GET /users` item. Platform administrators also receive `api_key_status` on each item that has a key.

## Singleton routes

Singleton routes accept only representation parameters such as `include_metadata`, `include_links`, `include_owner`, `include_members` and the deprecated sample `include_datasets` (replaced by `include_links`, default false).

## Related records

`GET /datasets/{id}/parents|children`, `GET /samples/{id}/parents|children` and a sample's embedded `datasets` return full dataset and sample items with `links` always null, so a relationship never nests further. `include_links` lists a record's relationships as `LinkedResource` references (MFID, type, name, direction, relationship type).

## Removed routes

`GET /users/{user_ref}/datasets` and `GET /users/{user_ref}/samples` were removed in 4.0.0; use `GET /datasets?accessible_to_user=` and `GET /samples?accessible_to_user=`. `GET /datasets/{dataset_mfid}/samples` was removed; use `GET /samples?dataset_mfid=`.

Sorting and time filters use `creation_time` and `modification_time`; see [Timestamps](timestamps.md).
