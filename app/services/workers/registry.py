"""The registry every worker kind shares: registration, renewal, removal and listing."""
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.auth.common import as_utc
from app.config import get_settings
from app.models.workers import WorkerRead, WorkerRegister, WorkerRegistered, clean_capabilities
from app.services.workers import live, pipelines
from app.tables import Worker

HEARTBEAT = timedelta(minutes=2, seconds=30)
WORKER_RETAIN = timedelta(days=1)


def register(engine, principal, worker_id: str, body: WorkerRegister) -> WorkerRegistered:
    """Create or renew a registration. A live worker id belongs to the account that registered it;
    an expired one may be taken over. Registrations unseen for WORKER_RETAIN are removed."""
    kept, ignored, schemas = clean_capabilities(body.capabilities, body.kind)
    for capability in kept:
        if capability.name in schemas:
            capability.parameters_schema_hash = pipelines.schema_hash(schemas[capability.name])
    for attempt in range(2):
        with Session(engine) as session:
            current = live.now()
            session.execute(delete(Worker).where(Worker.last_seen_at < current - WORKER_RETAIN, Worker.worker_id != worker_id))
            row = session.exec(select(Worker).where(Worker.worker_id == worker_id).with_for_update()).one_or_none()
            if row is not None and row.registered_by != principal.user_id:
                if live.is_live(row):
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
                pipelines.record_pipelines(session, worker_id, kept, schemas, current)
            try:
                session.commit()
            except IntegrityError:
                if attempt:
                    raise
                continue
            session.refresh(row)
            return WorkerRegistered(**_read(row).model_dump(), heartbeat_seconds=int(HEARTBEAT.total_seconds()), ignored=ignored)


def deregister(engine, worker_id: str) -> None:
    with Session(engine) as session:
        session.execute(delete(Worker).where(Worker.worker_id == worker_id))
        session.commit()


def list_workers(session: Session, kind: str | None = None, alive: bool | None = None) -> list[WorkerRead]:
    query = select(Worker).order_by(Worker.worker_id)
    if kind is not None:
        query = query.where(Worker.kind == kind)
    if alive is not None:
        cutoff = live.now() - live.TTL
        query = query.where(Worker.last_seen_at > cutoff if alive else Worker.last_seen_at <= cutoff)
    return [_read(row) for row in session.exec(query).all()]


def _read(row: Worker) -> WorkerRead:
    stores = sorted(store.id for store in get_settings().storage.stores if store.bucket in row.buckets)
    return WorkerRead(worker_id=row.worker_id, kind=row.kind, capabilities=row.capabilities, buckets=row.buckets, store_ids=stores, worker_version=row.worker_version, package_version=row.package_version, registered_at=row.registered_at, last_seen_at=row.last_seen_at, expires_at=as_utc(row.last_seen_at) + live.TTL, live=live.is_live(row))
