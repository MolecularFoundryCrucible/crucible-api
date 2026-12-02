"""What live ingestion workers offer, and why an ingestion request may wait for one."""
from sqlmodel import Session

from app.models.ingestion import IngestWarning
from app.models.workers import IngestorDetail
from app.services.workers import live


def capability_details(session: Session, kind: str, file_name: str | None = None) -> list[IngestorDetail]:
    """What live workers of this kind can do, sorted by name; when several describe the same capability,
    the most recently seen wins. With file_name, only those whose file_extensions match its ending."""
    merged = {}
    for row in live.live_rows(session, kind):
        for capability in row.capabilities:
            merged[capability["name"]] = IngestorDetail(**capability)
    details = [merged[name] for name in sorted(merged)]
    if file_name is not None:
        base = file_name.rsplit("/", 1)[-1].lower()
        details = [detail for detail in details if any(base.endswith(extension) for extension in detail.file_extensions)]
    return details


def ingest_warnings(session: Session, ingestion_class: str | None, bucket: str | None) -> list[IngestWarning]:
    """Why a queued ingestion request may wait: no live worker offers its ingestor, or none reads its file's bucket."""
    rows = live.live_rows(session, "ingestion")
    warnings = []
    if ingestion_class is None and not rows:
        warnings.append(IngestWarning(code="no_live_worker", message="No ingestion worker is live; the request waits in the queue until one is"))
    elif ingestion_class is not None and not any(ingestion_class in live.names(row) for row in rows):
        warnings.append(IngestWarning(code="no_live_worker", ingestion_class=ingestion_class, message=f"No live ingestion worker offers {ingestion_class} (see GET /ingestors)"))
    if rows and bucket and not any(bucket in row.buckets for row in rows):
        warnings.append(IngestWarning(code="store_not_read", bucket=bucket, message=f"No live ingestion worker reads bucket {bucket}"))
    return warnings
