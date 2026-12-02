"""When a worker counts as live: it renewed its registration within TTL."""
from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.auth.common import as_utc
from app.tables import Worker

TTL = timedelta(minutes=10)


def now() -> datetime:
    return datetime.now(timezone.utc)


def is_live(row: Worker) -> bool:
    return as_utc(row.last_seen_at) > now() - TTL


def live_rows(session: Session, kind: str) -> list[Worker]:
    return list(session.exec(select(Worker).where(Worker.kind == kind, Worker.last_seen_at > now() - TTL).order_by(Worker.last_seen_at)).all())


def names(row: Worker) -> set[str]:
    return {capability["name"] for capability in row.capabilities}


def capabilities(session: Session, kind: str) -> list[str]:
    """The sorted union of what live workers of this kind can do."""
    return sorted(set().union(*(names(row) for row in live_rows(session, kind))))
