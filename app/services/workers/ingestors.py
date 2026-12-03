"""What ingestion workers offer, and why an ingestion request may wait for one."""
from fastapi import HTTPException
from sqlmodel import Session

from app.models.ingestion import IngestWarning
from app.models.workers import IngestorDetail
from app.services.workers.catalog import offers


def ingestor_details(session: Session, file_name: str | None = None) -> list[IngestorDetail]:
    """The ingestors on offer, sorted by name. With file_name, only those whose file_extensions match its ending."""
    details = [IngestorDetail(name=offer.name, description=offer.description, file_extensions=offer.file_extensions, deployments=offer.deployments,
                              running=offer.running, last_seen_at=offer.last_seen_at) for offer in offers(session, "ingestion").values()]
    if file_name is not None:
        base = file_name.rsplit("/", 1)[-1].lower()
        details = [detail for detail in details if any(base.endswith(extension) for extension in detail.file_extensions)]
    return details


def require_offered(session: Session, ingestion_class: str) -> None:
    """422 for a named ingestor no deployment declares and no live worker offers: no worker would take the request."""
    offered = offers(session, "ingestion")
    if ingestion_class not in offered:
        raise HTTPException(status_code=422, detail={"code": "unknown_ingestor", "ingestion_class": ingestion_class, "message": f"No ingestion worker offers {ingestion_class} (see GET /ingestors)", "ingestors": list(offered)})


def ingest_warnings(session: Session, ingestion_class: str | None, bucket: str | None) -> list[IngestWarning]:
    """Why a queued ingestion request may wait: nothing offering its ingestor runs and nothing will start on
    its own, or no worker offering it reads its file's bucket."""
    offered = offers(session, "ingestion")
    candidates = [offered[ingestion_class]] if ingestion_class in offered else [] if ingestion_class else list(offered.values())
    warnings = []
    if all(offer.unattended for offer in candidates):
        message = f"No ingestion worker offering {ingestion_class} is running" if ingestion_class else "No ingestion worker is running"
        warnings.append(IngestWarning(code="no_live_worker", ingestion_class=ingestion_class, message=f"{message}; the request waits in the queue until one starts"))
    if candidates and bucket and not any(bucket in offer.buckets for offer in candidates):
        warnings.append(IngestWarning(code="store_not_read", bucket=bucket, message=f"No ingestion worker offering it reads bucket {bucket}"))
    return warnings
