"""What workers offer: everything a deployment declares, whether or not its workers run, plus what any live
worker offers. Liveness only says whether a request starts now or waits for a worker to start."""
from dataclasses import dataclass, field
from datetime import datetime

from sqlmodel import Session, select

from app.auth.common import as_utc
from app.services.workers import live
from app.tables import WorkerDeployment


@dataclass
class Offer:
    name: str
    description: str | None = None
    file_extensions: list[str] = field(default_factory=list)
    deployments: list[str] = field(default_factory=list)
    running: bool = False
    idle_is_normal: bool = False
    buckets: set[str] = field(default_factory=set)
    last_seen_at: datetime | None = None
    declared_at: datetime | None = None

    @property
    def unattended(self) -> bool:
        """Nothing offering it runs, and none of its deployments scales to zero: a request may wait indefinitely."""
        return not (self.running or self.idle_is_normal)


def offers(session: Session, kind: str) -> dict[str, Offer]:
    """Each capability by name. Its description and file extensions are those declared last."""
    found: dict[str, Offer] = {}

    def add(capability, declared_at, last_seen_at, buckets, deployment=None, scales_to_zero=False, running=False):
        offer = found.setdefault(capability["name"], Offer(name=capability["name"]))
        declared_at, last_seen_at = as_utc(declared_at), as_utc(last_seen_at)
        if offer.declared_at is None or declared_at >= offer.declared_at:
            offer.description, offer.file_extensions, offer.declared_at = capability.get("description"), list(capability.get("file_extensions") or []), declared_at
        if deployment is not None and deployment not in offer.deployments:
            offer.deployments.append(deployment)
        offer.running = offer.running or running
        offer.idle_is_normal = offer.idle_is_normal or scales_to_zero
        offer.buckets.update(buckets)
        offer.last_seen_at = max(filter(None, (offer.last_seen_at, last_seen_at)))

    for row in session.exec(select(WorkerDeployment).where(WorkerDeployment.kind == kind)).all():
        for capability in row.capabilities:
            add(capability, row.declared_at, row.last_seen_at, row.buckets, row.name, row.scales_to_zero)
    for row in live.live_rows(session, kind):
        for capability in row.capabilities:
            add(capability, row.registered_at, row.last_seen_at, row.buckets, row.deployment, row.scales_to_zero, running=True)
    for offer in found.values():
        offer.deployments.sort()
    return dict(sorted(found.items()))
