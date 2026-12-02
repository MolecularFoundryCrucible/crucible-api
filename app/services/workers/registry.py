"""The registry every worker kind shares: registration, renewal, removal and listing."""
import re
from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.auth.common import as_utc
from app.config import get_settings
from app.models.ingestion import INGESTION_CLASS_PATTERN
from app.models.pipelines import PIPELINE_NAME_PATTERN
from app.models.workers import EXTENSION_PATTERN, Capability, IgnoredEntry, WorkerRead, WorkerRegister, WorkerRegistered
from app.services.workers import live, pipelines
from app.tables import Worker

HEARTBEAT = timedelta(minutes=2, seconds=30)
WORKER_RETAIN = timedelta(days=1)
MAX_DESCRIPTION = 2000
MAX_EXTENSIONS = 50
FIELDS = {"ingestion": {"name", "description", "file_extensions"}, "postprocessing": {"name", "description", "parameters_schema"}}
NAMES = {"ingestion": (INGESTION_CLASS_PATTERN, "ingestor"), "postprocessing": (PIPELINE_NAME_PATTERN, "pipeline")}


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


def clean_capabilities(raw: list[dict[str, Any]], kind: str = "ingestion") -> tuple[list[Capability], list[IgnoredEntry], dict[str, dict]]:
    """Keep what is valid of each capability and report the rest, so one bad entry does not cost the
    worker its registration: a bad or repeated name drops that capability, a bad field only that field.
    Extensions are lowercased and given their leading dot. Also returns each pipeline's parameters
    schema by name: none sent means no parameters; an invalid one is left out."""
    kept, ignored, seen, schemas = [], [], set(), {}
    pattern, noun = NAMES[kind]
    for entry in raw:
        name = entry.get("name")
        label = name if isinstance(name, str) else None
        if not isinstance(name, str) or not re.fullmatch(pattern, name):
            ignored.append(IgnoredEntry(name=label, field="name", reason=f"not a valid {noun} name"))
            continue
        if name in seen:
            ignored.append(IgnoredEntry(name=name, field="name", reason="listed more than once"))
            continue
        seen.add(name)
        description = entry.get("description")
        if description is not None and not isinstance(description, str):
            ignored.append(IgnoredEntry(name=name, field="description", reason="not a string"))
            description = None
        elif description is not None and len(description) > MAX_DESCRIPTION:
            ignored.append(IgnoredEntry(name=name, field="description", reason=f"longer than {MAX_DESCRIPTION} characters"))
            description = None
        extensions = set()
        listed = (entry.get("file_extensions") or []) if kind == "ingestion" else []
        if not isinstance(listed, list):
            ignored.append(IgnoredEntry(name=name, field="file_extensions", reason="not a list"))
            listed = []
        for extension in listed:
            normal = extension.strip().lower() if isinstance(extension, str) else None
            if normal and not normal.startswith("."):
                normal = "." + normal
            if normal is None or not re.fullmatch(EXTENSION_PATTERN, normal):
                ignored.append(IgnoredEntry(name=name, field="file_extensions", reason=f"not a file extension: {extension!r}"))
            elif len(extensions) >= MAX_EXTENSIONS:
                ignored.append(IgnoredEntry(name=name, field="file_extensions", reason=f"more than {MAX_EXTENSIONS}: {extension!r}"))
            else:
                extensions.add(normal)
        if kind == "postprocessing":
            schema = entry.get("parameters_schema", pipelines.NO_PARAMETERS)
            problem = pipelines.schema_problem(schema)
            if problem is None:
                schemas[name] = schema
            else:
                ignored.append(IgnoredEntry(name=name, field="parameters_schema", reason=problem))
        for key in sorted(set(entry) - FIELDS[kind]):
            ignored.append(IgnoredEntry(name=name, field=key, reason="unknown field"))
        kept.append(Capability(name=name, description=description, file_extensions=sorted(extensions)))
    return kept, ignored, schemas


def _read(row: Worker) -> WorkerRead:
    stores = sorted(store.id for store in get_settings().storage.stores if store.bucket in row.buckets)
    return WorkerRead(worker_id=row.worker_id, kind=row.kind, capabilities=row.capabilities, buckets=row.buckets, store_ids=stores, worker_version=row.worker_version, package_version=row.package_version, registered_at=row.registered_at, last_seen_at=row.last_seen_at, expires_at=as_utc(row.last_seen_at) + live.TTL, live=live.is_live(row))
