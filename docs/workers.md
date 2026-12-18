# Workers

Workers are the processes that take work from RabbitMQ: ingestion workers run ingestors on uploaded files, postprocessing workers run pipelines on datasets. Each worker tells the API what it can do, so the API can list what is available, refuse requests nothing can serve, and warn when a request may wait. The API only publishes the work; any worker consuming the queue may take it.

Terms used below:

- **Deployment**: a group of identical workers, such as one Kubernetes Deployment or Compose service. The API remembers what a deployment declared even when none of its workers runs.
- **Declared**: what a deployment's workers last said they offer (ingestors or pipelines, buckets, versions).
- **Offered**: declared by some deployment, or offered by a live worker without one. Only offered ingestors and pipelines are listed and accepted.
- **Live** or **running**: a worker that sent a heartbeat in the last 10 minutes.

## Running a worker

1. Give the worker a service account. Ingestion workers need the `admin` platform role for the ingestion itself; postprocessing workers need it to register, since pipeline schemas decide which records a request may name.
2. Set `WORKER_DEPLOYMENT` to a name unique to this API. On Kubernetes use `<namespace>.<deployment>`, such as `crucible-staging.ingestion-small`.
3. Set `WORKER_SCALES_TO_ZERO=true` if the deployment runs no worker while its queue is empty, as with KEDA.

The worker registers itself at startup; nothing else is needed when it is deployed, upgraded or scaled.

## Registration

A worker sends `PUT /workers/{worker_id}` at startup and then every `heartbeat_seconds` from the response (150 s). It stays live until `expires_at`, 10 minutes after its last call. On a clean shutdown it sends `DELETE /workers/{worker_id}`, which succeeds even when the registration is gone. When the API answers an error, the worker keeps running and keeps sending heartbeats.

```json
{"kind": "ingestion",
 "deployment": "crucible-staging.ingestion-small", "scales_to_zero": true,
 "capabilities": [{"name": "MrcIngestor", "description": "MRC electron microscopy maps",
                   "file_extensions": [".mrc"]},
                  {"name": "H5Ingestor"}],
 "buckets": ["mf-storage-prod"], "worker_version": "0.4.1", "package_version": "0.2.1"}
```

- `worker_id`: stable for one running instance, such as the pod name; 1 to 128 letters, digits, `_`, `.`, `:` or `-`, starting with a letter or digit. While it is live it belongs to the account that registered it; another account gets 409 `worker_id_taken`. `DELETE /workers/{worker_id}` removes only a worker the calling account registered, unless that account has the platform admin role.
- `kind`: `ingestion` or `postprocessing`.
- `deployment`: the deployment's name, same format as `worker_id` (`WORKER_DEPLOYMENT`). Optional, but a worker without one is listed only while it is live. A new name starts a new deployment; forget the old one.
- `scales_to_zero`: whether the deployment may run no worker (`WORKER_SCALES_TO_ZERO`); default false.
- `capabilities`: up to 500 ingestors or pipelines, each with a unique `name` and an optional `description` (up to 2000 characters). Ingestors may list `file_extensions`, such as `.mrc` or `.tar.gz`, compared without case. Pipelines carry a `parameters_schema` (see below).
- `buckets`: up to 50 buckets the worker can read, shown as `store_ids` in listings.
- `worker_version` and `package_version`: the worker's version and, for ingestion, crucible-ingestion's.

Bad metadata never costs a worker its registration. A bad or repeated name drops that capability, a bad extension or overlong description drops that field, an extension without its dot gets one, and the response lists what was dropped in `ignored` (`name`, `field`, `reason`) for the worker to log. Only a malformed request, such as an unknown `kind` or more than 500 capabilities, is refused with 422.

Registrations are accepted while ingestion is disabled. Those not renewed for a day are deleted; what their deployment declared stays.

### Pipeline parameter schemas

A pipeline's `name` matches `^[a-z][a-z0-9_]{0,62}$`. Its `parameters_schema` is a JSON Schema (Draft 2020-12, at most 64 KB), such as a pydantic model's `model_json_schema()`; without one the pipeline takes no parameters. A string parameter that names a record carries `"x-crucible-record": "dataset"` or `"sample"` (and `"format": "mfid"`), so the API can check the caller may read it.

The schema may use `properties`, `additionalProperties`, `items`, `prefixItems`, `anyOf`, `oneOf`, `allOf` and local `$ref` to `$defs`, plus the usual annotations and limits. It may not be recursive, use `pattern` or `patternProperties`, or nest deeper than 32 levels counting through every `$ref`. An invalid schema is listed in `ignored` and the previous one is kept.

## Deployments

A deployment keeps what its workers declared after they stop, so an ingestor or pipeline whose workers scale to zero stays offered, and a request for it is queued for the next worker the queue starts.

- **Updating.** A worker that is new, or that declares anything different from its last registration, replaces its deployment's declaration. A heartbeat that changes nothing does not. In a rollout the new workers' declaration therefore wins as soon as they start, and old workers still running cannot switch it back. When several deployments describe the same ingestor or pipeline, or register different schemas for it, the latest declaration wins.
- **Safeguards.** A worker declaring nothing never replaces a non-empty declaration (logged as `worker_deployment_empty_declaration`); dropped capabilities are logged as `worker_deployment_dropped`. A worker of another kind gets 409 `deployment_kind_mismatch`. A deployment belongs to the account that registered it: a worker of another account gets 409 `deployment_taken`, live workers or not. To move workers to another service account, start them under a new deployment name, check in `GET /workers/deployments` that it declares the same ingestors or pipelines, then stop the old workers and remove the old deployment. Removing a deployment first would [retire](#retiring) what only it declares and fail the work waiting for it; registering again does not undo that.
- **During a rollout** an old worker may receive a request for an ingestor only the new workers have. It requeues the message after about 30 s, and fails the request as not supported once nothing offers the ingestor.

### Retiring

What a deployment stops declaring is no longer listed, but work already queued for it stays queued. Only an administrator retires an ingestor or pipeline, which fails the requests and runs still waiting for it.

| Action | How |
|---|---|
| List deployments, their declarations and live workers | `python -m app.cli workers list` or `GET /workers/deployments` |
| Remove a deployment that is no longer deployed | `python -m app.cli workers forget <deployment>` or `DELETE /workers/deployments/{name}` |
| Retire one ingestor or pipeline from every deployment | `python -m app.cli workers retire <kind> <name>` |

- Removing a deployment retires only what no other deployment declares and no live worker offers. It succeeds when there is no such deployment.
- `retire` changes nothing while a live worker still offers the name.
- Stop a deployment's workers first: a live worker declares it again.
- The CLI commands are dry runs unless given `--commit`; they print what would be retired and how much work would fail.
- Only work still `requested` is failed. A run gets `error` "The pipeline was retired before the run started."; an ingestion request gets a `retired` warning.

## What clients see

| Route | Returns |
|---|---|
| `GET /ingestors` | Offered ingestor names, sorted; empty when ingestion is disabled |
| `GET /ingestors/details` | Each offered ingestor's description, file extensions, `deployments`, `running` (live workers offering it) and `last_seen_at`; `?file_name=scan.mrc` keeps those whose extensions match |
| `GET /pipelines` | Each offered pipeline's description, `parameters_schema`, `deployments`, `running` and `last_seen_at` |
| `GET /workers` | Registrations kept, by `worker_id`; `?kind=` and `?live=`; administrators and support |
| `GET /workers/deployments`, `/{name}` | Deployments with their declaration and `running`; `?kind=`; 404 `unknown_deployment`; administrators and support |

A pipeline is added by deploying its worker and the queue binding in the worker's topology file; the API needs no change.

`POST /files/{file_id}/ingest` with `status=requested` refuses a named ingestor that is not offered with 422 `unknown_ingestor`, listing the offered `ingestors`. Without a name the worker auto-detects, and the request is never refused.

`POST /datasets/{dataset_mfid}/postprocess` refuses a pipeline that is not offered with 422 `unknown_pipeline`, and checks the parameters against its schema (422 `invalid_parameters`, with each error's `path` and `message`) and that the caller can read every record they name (422 `invalid_record_reference`, also for a missing record). The run records the schema's SHA-256 as `parameters_schema_hash`. The worker validates the parameters again and fails a run it cannot accept.

Both return `warnings` and keep them on the request or run, so `GET /ingestion_requests/{id}` and the run show them later. The API logs each one it returns as `ingest_warning` or `postprocessing_warning`.

| Warning | Meaning |
|---|---|
| `no_live_worker` | Nothing offering it is running and none of its deployments scales to zero, so the work waits until a worker starts |
| `store_not_read` | Ingestion only: no deployment or live worker offering the ingestor reads the file's bucket |
| `queue_deferred` | RabbitMQ did not take the message at once; it is sent again automatically |
| `retired` | Ingestion only, added later: the ingestor was retired before the request was processed |

## Monitoring

Worker health is not part of the API's `/health`, and with deployments that scale to zero no running worker is normal. Alert on work that waits instead: the age of the oldest message on each queue, or requests and runs still `requested` long after `published_at`. For deployments that do not scale to zero, also alert when `running` is 0 in `GET /workers/deployments`.

## Sending work

An ingestion request or postprocessing run is saved first and then published to RabbitMQ as a persistent message, with publisher confirms and the mandatory flag, so the API knows whether RabbitMQ took it. `published_at` records when it did. When RabbitMQ is down, blocks the connection for 10 s, or has no exchange or queue for the message, the request is still accepted: it stays `requested` with `published_at` null (ingest adds a `queue_deferred` warning), and `python -m app.cli messaging publish-pending`, scheduled every minute, sends it once RabbitMQ takes it. Work still unsent a day after it was made is marked failed. A message may reach a worker twice (for example when a publish succeeds but recording it does not); workers skip a request or run that is already complete or failed.

## Messages and topology

[asyncapi.yaml](asyncapi.yaml) is the message contract: the exchanges, routing keys, message bodies and AMQP properties the API publishes. Every message carries `message_id` (`ingestion-request:<id>` or `postprocessing-run:<id>`, the same each time the same work is sent, so a consumer can recognise a repeat), `type` (`crucible.ingestion.requested.v1` or `crucible.postprocessing.requested.v1`), `timestamp`, `content_type` `application/json` and `app_id` `crucible-api`.

Where the API publishes depends on `RMQ_EXCHANGE`, which is unset or `crucible` (the names the topology file declares; any other value stops the server):

| `RMQ_EXCHANGE` | Ingestion | Postprocessing |
|---|---|---|
| unset | default exchange, key `ingestion-<RMQ_ROUTING_SUFFIX>-<tier>` | default exchange, key the pipeline name with `-` for `_` |
| `crucible` | `crucible.ingestion`, key the tier (`small`, `medium`, `large`) | `crucible.postprocessing`, key the pipeline name with `-` for `_` |

With the exchanges, the API declares nothing at run time. Its topology is `10-crucible-api.json` in `/usr/share/crucible/rabbitmq/` of the image (`rabbitmq/` in this repository): the two exchanges, as a RabbitMQ definitions document. Each worker image ships its own file (`50-<worker>.json`) with its quorum queues, their `.failed` queues and its bindings, and the deployment adds `00-<deployment>.json` with the vhost, users, permissions and policies. A broker loading a directory imports the files one by one in name order, so the prefixes matter, and the deployment's `00-` file must create the vhost first (a broker loading definitions at boot creates none); a deployment may instead merge them into one document. An environment moves to the exchanges by deploying that topology and then setting `RMQ_EXCHANGE`; unsetting it returns to the queue names.

## Later

These are recorded designs, not implemented.

### Request-scoped tokens instead of an administrator key

The ingestion worker uses an administrator key because an ingestion writes beyond the request's dataset: it creates samples and child datasets on behalf of the uploader, links samples to existing parents, and reads samples in other projects. The least-privilege design follows OAuth token exchange (RFC 8693):

- A service account with an "ingestion worker" capability, set by an administrator, may only register and update ingestion requests.
- When it marks a request `started`, the API issues a short-lived access token for that request that acts as the person who requested the ingestion, records the service account as the actor, and expires when the request ends or after about an hour.
- The worker runs the ingestion with that token, so every call has exactly the uploader's permissions, new records are owned by the uploader, and audit events name both. The worker's key drops its administrator role.

Ingestions the uploader could not do by hand would then fail, such as reading samples in a project they are not in; test those ingestors on staging before removing the administrator role.

### Routing by store

All ingestion workers of a size tier consume the same queue, which is enough while every worker runs the same image and reads the same buckets. When workers differ, for example one on a lab machine that only reads the `lab-nas` store, the routing key gains the store, such as `<tier>.<store_id>` on `crucible.ingestion` (a topic exchange, so no redeclaration), and each worker binds its queue only to the patterns it can serve. A worker that binds `small.#` today matches both `small` and a later `small.<store_id>`. Registration keeps advertising what the workers offer.
