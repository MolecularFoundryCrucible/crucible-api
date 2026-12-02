from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.models.ingestion import IngestWarning
from app.models.workers import IngestorDetail, WorkerRead, WorkerRegister, WorkerRegistered, clean_capabilities
from app.services.pipelines import NO_PARAMETERS, PIPELINE_RETAIN, schema_hash
from app.tables import PipelineRegistration, Worker

TTL = timedelta(minutes=10)
HEARTBEAT = timedelta(minutes=2, seconds=30)
WORKER_RETAIN = timedelta(days=1)


def now() -> datetime:
    return datetime.now(timezone.utc)


def register(engine, principal, worker_id: str, body: WorkerRegister) -> WorkerRegistered:
    """Create or renew a registration. A live worker id belongs to the account that registered it;
    an expired one may be taken over. Registrations unseen for WORKER_RETAIN are removed."""
    kept, ignored, schemas = clean_capabilities(body.capabilities, body.kind)
    for capability in kept:
        if capability.name in schemas:
            capability.parameters_schema_hash = schema_hash(schemas[capability.name])
    for attempt in range(2):
        with Session(engine) as session:
            current = now()
            session.execute(delete(Worker).where(Worker.last_seen_at < current - WORKER_RETAIN, Worker.worker_id != worker_id))
            row = session.exec(select(Worker).where(Worker.worker_id == worker_id).with_for_update()).one_or_none()
            if row is not None and row.registered_by != principal.user_id:
                if _live(row):
                    raise HTTPException(409, {"code": "worker_id_taken", "worker_id": worker_id, "message": "Another account's live worker has this id"})
                session.delete(row)
                session.flush()
                row = None
            if row is None:
                row = Worker(worker_id=worker_id, kind=body.kind, registered_by=principal.user_id, registered_at=current, last_seen_at=current)
            row.kind, row.capabilities, row.buckets = body.kind, [capability.model_dump() for capability in kept], list(body.buckets)
            row.worker_version, row.package_version, row.last_seen_at = body.worker_version, body.package_version, current
            session.add(row)
            if body.kind == "postprocessing":
                _record_pipelines(session, worker_id, kept, schemas, current)
            try:
                session.commit()
            except IntegrityError:
                if attempt:
                    raise
                continue
            session.refresh(row)
            return WorkerRegistered(**_read(row).model_dump(), heartbeat_seconds=int(HEARTBEAT.total_seconds()), ignored=ignored)


def live_pipelines(session: Session) -> set[str]:
    return set(capabilities(session, "postprocessing"))


def pipelines(session: Session) -> list[PipelineRegistration]:
    """The pipelines a worker registered within PIPELINE_RETAIN of now, by name."""
    return list(session.exec(select(PipelineRegistration).where(PipelineRegistration.last_seen_at > now() - PIPELINE_RETAIN).order_by(PipelineRegistration.name)).all())


def pipeline(session: Session, name: str) -> PipelineRegistration | None:
    row = session.get(PipelineRegistration, name)
    return row if row is not None and _utc(row.last_seen_at) > now() - PIPELINE_RETAIN else None


def deregister(engine, worker_id: str) -> None:
    with Session(engine) as session:
        session.execute(delete(Worker).where(Worker.worker_id == worker_id))
        session.commit()


def capabilities(session: Session, kind: str) -> list[str]:
    """The sorted union of what live workers of this kind can do."""
    return sorted(set().union(*(_names(row) for row in _live_rows(session, kind))))


def capability_details(session: Session, kind: str, file_name: str | None = None) -> list[IngestorDetail]:
    """What live workers of this kind can do, sorted by name; when several describe the same capability,
    the most recently seen wins. With file_name, only those whose file_extensions match its ending."""
    merged = {}
    for row in _live_rows(session, kind):
        for capability in row.capabilities:
            merged[capability["name"]] = IngestorDetail(**capability)
    details = [merged[name] for name in sorted(merged)]
    if file_name is not None:
        base = file_name.rsplit("/", 1)[-1].lower()
        details = [detail for detail in details if any(base.endswith(extension) for extension in detail.file_extensions)]
    return details


def list_workers(session: Session, kind: str | None = None, live: bool | None = None) -> list[WorkerRead]:
    query = select(Worker).order_by(Worker.worker_id)
    if kind is not None:
        query = query.where(Worker.kind == kind)
    if live is not None:
        cutoff = now() - TTL
        query = query.where(Worker.last_seen_at > cutoff if live else Worker.last_seen_at <= cutoff)
    return [_read(row) for row in session.exec(query).all()]


def ingest_warnings(session: Session, ingestion_class: str | None, bucket: str | None) -> list[IngestWarning]:
    """Why a queued ingestion request may wait: no live worker offers its ingestor, or none reads its file's bucket."""
    rows = _live_rows(session, "ingestion")
    warnings = []
    if ingestion_class is None and not rows:
        warnings.append(IngestWarning(code="no_live_worker", message="No ingestion worker is live; the request waits in the queue until one is"))
    elif ingestion_class is not None and not any(ingestion_class in _names(row) for row in rows):
        warnings.append(IngestWarning(code="no_live_worker", ingestion_class=ingestion_class, message=f"No live ingestion worker offers {ingestion_class} (see GET /ingestors)"))
    if rows and bucket and not any(bucket in row.buckets for row in rows):
        warnings.append(IngestWarning(code="store_not_read", bucket=bucket, message=f"No live ingestion worker reads bucket {bucket}"))
    return warnings


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _live(row: Worker) -> bool:
    return _utc(row.last_seen_at) > now() - TTL


def _read(row: Worker) -> WorkerRead:
    stores = sorted(store.id for store in get_settings().storage.stores if store.bucket in row.buckets)
    return WorkerRead(worker_id=row.worker_id, kind=row.kind, capabilities=row.capabilities, buckets=row.buckets, store_ids=stores, worker_version=row.worker_version, package_version=row.package_version, registered_at=row.registered_at, last_seen_at=row.last_seen_at, expires_at=_utc(row.last_seen_at) + TTL, live=_live(row))


def _offered_by_others(session: Session, worker_id: str, name: str, digest: str) -> bool:
    return any(
        capability["name"] == name and capability.get("parameters_schema_hash") == digest
        for row in _live_rows(session, "postprocessing") if row.worker_id != worker_id
        for capability in row.capabilities
    )


def _record_pipelines(session: Session, worker_id: str, kept, schemas: dict[str, dict], current: datetime) -> None:
    """Keep each pipeline as registered. A new schema replaces the stored one only once no other live worker
    still offers the stored one, so a rollout switches once, when the last old worker is gone. An invalid
    schema or a missing description leaves the stored one in place. Rows are taken in name order, so
    concurrent registrations lock them in the same order."""
    for capability in sorted(kept, key=lambda capability: capability.name):
        row = session.exec(select(PipelineRegistration).where(PipelineRegistration.name == capability.name).with_for_update()).one_or_none()
        if row is None:
            schema = schemas.get(capability.name, NO_PARAMETERS)
            row = PipelineRegistration(name=capability.name, parameters_schema=schema, schema_hash=schema_hash(schema), last_seen_at=current)
        elif capability.parameters_schema_hash not in (None, row.schema_hash) and not _offered_by_others(session, worker_id, row.name, row.schema_hash):
            row.parameters_schema, row.schema_hash = schemas[capability.name], capability.parameters_schema_hash
        if capability.description is not None:
            row.description = capability.description
        row.last_seen_at = current
        session.add(row)


def _live_rows(session: Session, kind: str) -> list[Worker]:
    return list(session.exec(select(Worker).where(Worker.kind == kind, Worker.last_seen_at > now() - TTL).order_by(Worker.last_seen_at)).all())


def _names(row: Worker) -> set[str]:
    return {capability["name"] for capability in row.capabilities}
