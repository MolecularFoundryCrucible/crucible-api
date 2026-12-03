# Workers

Workers are the processes that take work from the message broker, such as the ingestion workers. Each one tells the API what it can do and which deployment it belongs to, so the API can advertise what the deployments offer, also while their workers are scaled to zero, and warn when a request has no worker to take it. Dispatch itself is unchanged: the API publishes to RabbitMQ and any worker consuming the queue may take the message.

## Registration

A worker sends `PUT /workers/{worker_id}` at startup and then every `heartbeat_seconds` from the response (150 s today). Its registration is live until `expires_at`, 10 minutes after the last call, so a worker that stops without deregistering drops out on its own. On a clean shutdown it sends `DELETE /workers/{worker_id}`, which succeeds whether or not the registration exists. A worker should keep running, and keep sending its heartbeat, when the API answers an error.

```json
{"kind": "ingestion",
 "capabilities": [{"name": "MrcIngestor", "description": "MRC electron microscopy maps", "file_extensions": [".mrc"]},
                  {"name": "H5Ingestor"}],
 "buckets": ["mf-storage-prod"], "worker_version": "0.4.1", "package_version": "0.2.1",
 "deployment": "ingestion-gpu", "scales_to_zero": true}
```

- `worker_id`: chosen by the worker and stable for one running instance, such as its hostname (the pod name in Kubernetes); 1 to 128 letters, digits, `_`, `.`, `:` or `-`, starting with a letter or digit. A live registration belongs to the account that made it: another account gets 409 `worker_id_taken` until it expires.
- `kind`: `ingestion` or `postprocessing`.
- `capabilities`: for `ingestion`, the ingestors the worker runs (crucible-ingestion's selectable ingestors), at most 500, each with a unique `name`. `description` (up to 2000 characters) and `file_extensions` (file name endings with the leading dot, such as `.mrc` or `.tar.gz`, compared without case) are optional and filled in as ingestors declare them. Bad metadata never costs a worker its registration: an extension without its dot gets one, a bad extension or an overlong description is left out, a bad or repeated name drops that capability, and the response lists everything left out in `ignored` (`name`, `field`, `reason`) for the worker to log. Only a malformed request (an unknown `kind`, wrong types, more than 500 capabilities) is refused with 422.
- `capabilities` for `postprocessing`: the pipelines the worker runs, each with a `name` (`^[a-z][a-z0-9_]{0,62}$`), a `description`, and its `parameters_schema`: the JSON Schema (Draft 2020-12, at most 64 KB, only local `$ref`) of its parameters, such as a pydantic model's `model_json_schema()`. No schema means the pipeline takes no parameters; an invalid one is listed in `ignored` and the previous one is kept. A string parameter that names a record carries `"x-crucible-record": "dataset"` or `"sample"` (and `"format": "mfid"`). Only what the record check can follow is accepted: `properties`, `additionalProperties`, `items`, `prefixItems`, `anyOf`, `oneOf`, `allOf` and `$ref` to `$defs`, plus the usual annotations and limits; no recursive models, no `pattern` or `patternProperties` (unbounded regular expressions), and nesting up to 32 levels, counted through every `$ref`. When workers register different schemas for a pipeline, as in a rollout, the latest declaration wins: a new or changed worker's schema replaces the stored one, and the heartbeats of old workers do not switch it back.
- `buckets`: the buckets the worker can read, at most 50. The API maps them to its stores (`store_ids` in the listings).
- `worker_version` and `package_version`: the worker's version and, for `ingestion`, crucible-ingestion's.
- `deployment`: the name of the group of identical workers this one belongs to, unique to this API (`WORKER_DEPLOYMENT` in crucible-worker); the same pattern as `worker_id`. On Kubernetes use `<namespace>.<deployment>`, so clusters sharing an API never pick the same name. Optional, but a worker without one is listed only while it is live. Changing it starts a new deployment; forget the old one.
- `scales_to_zero`: true when the deployment runs no worker while its queue is empty, as with KEDA (`WORKER_SCALES_TO_ZERO` in crucible-worker); default false.

Registration needs a service account, of any platform role for `ingestion` and with the `admin` platform role for `postprocessing`, since pipeline schemas decide which records a request may name; a person's key is refused with 403. The ingestion worker's key still needs the `admin` platform role for the ingestion itself (see [Later](#later) for the narrower design). It is accepted while ingestion is disabled, so turning ingestion off does not need the workers changed. Registrations not renewed for a day are removed when a worker next registers; what their deployment declares stays.

## Deployments

A deployment is what stays when its workers stop: the API keeps, per deployment, the capabilities, buckets, versions and `scales_to_zero` its workers declare, and lists them until an administrator removes the deployment. So an ingestor or pipeline whose workers scale to zero stays offered, and a request for it is queued for the next worker the queue starts.

- A worker that is new, or that declares something different from its previous registration (capabilities, buckets, versions, `deployment` or `scales_to_zero`), replaces what its deployment declares. A heartbeat that changes nothing does not, so in a rollout the new workers' declaration wins once they start, and the old workers still running cannot switch it back. A worker that declares nothing never replaces a deployment that declares something; the API logs `worker_deployment_empty_declaration` instead, and `worker_deployment_dropped` when a declaration drops capabilities.
- A deployment belongs to its kind: a worker of another kind is refused with 409 `deployment_kind_mismatch`. While another account's worker of the deployment is live, a changed declaration from a different account is refused with 409 `deployment_taken`.
- What a worker stops declaring is no longer listed, but nothing is failed: requests and runs already queued for it stay queued. Only an administrator retires: `DELETE /workers/deployments/{name}` (platform administrators; succeeds when there is no such deployment) or `python -m app.cli workers forget <deployment>` removes a deployment, and `python -m app.cli workers retire <kind> <name>` takes one ingestor or pipeline out of every deployment. Either fails the requests and runs still waiting for an ingestor or pipeline that nothing offers any more: a run gets `error` "The pipeline was retired before the run started.", an ingestion request a `retired` warning. A live worker declares its deployment again, so stop it first. The CLI commands are dry runs unless given `--commit`; `python -m app.cli workers list` shows every deployment, how many of its workers are live, and what it declares.
- The migration to 4.3.0 keeps the pipelines registered before it as a deployment `before-4.3.0`. Once the postprocessing workers have registered with their own deployments, `python -m app.cli workers forget before-4.3.0 --commit` retires the pipelines none of them offers.

## What the API does with it

- `GET /ingestors` lists the names of the ingestors the deployments declare or a live worker offers, sorted. `GET /ingestors/details` adds each one's description, file extensions, `deployments`, `running` (how many live workers offer it) and `last_seen_at`; with `?file_name=scan.mrc` it returns only the ingestors whose extensions match, as suggestions for that file. When deployments describe the same ingestor differently, the latest declaration wins. Both are empty when ingestion is disabled.
- `GET /pipelines` lists the pipelines the same way, with the latest declared description and `parameters_schema`, `deployments`, `running` and `last_seen_at`. A pipeline is added by deploying its worker and the queue binding in the worker's topology file; the API needs no change.
- `POST /datasets/{dataset_mfid}/postprocess` accepts a listed pipeline, running or not, and checks the parameters against its schema (422 `invalid_parameters`, with each error's `path` and `message`) and that every record they name is one the caller can read (422 `invalid_record_reference`, the same for a missing record). The run records the schema's SHA-256 as `parameters_schema_hash`, and keeps `warnings`: `no_live_worker` and `queue_deferred`, logged as `postprocessing_warning`. The parameters are sent as given; the worker validates them again and reports a run it cannot accept as failed.
- `GET /workers` lists the registrations kept, live or not, sorted by `worker_id` (filter with `?kind=ingestion` and `?live=true` or `false`), with their deployment, versions and stores. `GET /workers/deployments` (`?kind=` too) lists the deployments with what they declare and `running`, and `GET /workers/deployments/{name}` returns one (404 `unknown_deployment`). Administrators and support may read both.
- `POST /files/{file_id}/ingest` with `status=requested` refuses an ingestor that nothing offers with 422 `unknown_ingestor` (with the offered `ingestors`); without an ingestor it auto-detects and is never refused. It queues the request and returns `warnings`: `no_live_worker` when no worker offering the named ingestor (or no ingestion worker, when none is named) runs and none of its deployments scales to zero, and `store_not_read` when no deployment or live worker offering it reads the file's bucket. The request keeps them, with `queue_deferred` when the message queue did not take it at once, so `GET /ingestion_requests/{id}` shows them later, and the API logs each one as `ingest_warning request=<id> code=<code>`.

Worker health is not part of the API's `/health`, and with deployments that scale to zero no live worker is normal. Alert on work that waits instead: the age of the oldest message on each queue in the broker's monitoring, or requests and runs still `requested` long after `published_at`; and, for deployments that do not scale to zero, on `running` of 0 in `GET /workers/deployments`.

## Sending work

An ingestion request or postprocessing run is saved first and then published to RabbitMQ as a persistent message, with publisher confirms and the mandatory flag, so the API knows whether RabbitMQ took it. `published_at` records when it did. When RabbitMQ is down, blocks the connection for 10 s, or has no exchange or queue for the message, the request is still accepted: it stays `requested` with `published_at` null (ingest adds a `queue_deferred` warning), and `python -m app.cli messaging publish-pending`, scheduled every minute, sends it once RabbitMQ takes it. Work still unsent a day after it was made is marked failed. A message may reach a worker twice (for example when a publish succeeds but recording it does not); workers skip a request that is already complete.

## Messages and topology

[asyncapi.yaml](asyncapi.yaml) is the message contract: the exchanges, routing keys, message bodies and AMQP properties the API publishes. Every message carries `message_id` (`ingestion-request:<id>` or `postprocessing-run:<id>`, the same each time the same work is sent, so a consumer can recognise a repeat), `type` (`crucible.ingestion.requested.v1` or `crucible.postprocessing.requested.v1`), `timestamp`, `content_type` `application/json` and `app_id` `crucible-api`.

Where the API publishes depends on `RMQ_EXCHANGE`, which is unset or `crucible` (the names the topology file declares; any other value stops the server):

| `RMQ_EXCHANGE` | Ingestion | Postprocessing |
|---|---|---|
| unset | default exchange, key `ingestion-<RMQ_ROUTING_SUFFIX>-<tier>` | default exchange, key the pipeline name with `-` for `_` |
| `crucible` | `crucible.ingestion`, key the tier (`small`, `medium`, `large`) | `crucible.postprocessing`, key the pipeline name with `-` for `_` |

With the exchanges, the API declares nothing at run time. Its topology is `10-crucible-api.json` in `/usr/share/crucible/rabbitmq/` of the image (`rabbitmq/` in this repository): the two exchanges, as a RabbitMQ definitions document. Each worker image ships its own file (`50-<worker>.json`) with its quorum queues, their `.failed` queues and its bindings, and the deployment adds `00-<deployment>.json` with the vhost, users, permissions and policies. A broker loading a directory imports the files one by one in name order, so the prefixes matter, and the deployment's `00-` file must create the vhost first (a broker loading definitions at boot creates none); a deployment may instead merge them into one document. An environment moves to the exchanges by deploying that topology and then setting `RMQ_EXCHANGE`; unsetting it returns to the queue names.

## Rollouts

The broker hands a message to any worker on its queue, so during a rollout an old worker may receive a request for an ingestor only the new one has. Such a worker waits about 30 s and requeues the message, and takes the not-supported path when nothing offers the ingestor. Upgrading a deployment needs nothing else: its new workers replace what it declares when they register, and an ingestor or pipeline they no longer offer is no longer listed, while the work already queued for it waits until an administrator retires it.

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
