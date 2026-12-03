"""Retiring what workers offered: only an administrator does it, by removing a deployment or one capability.
A worker that stops declaring something only stops listing it; work already queued for it stays queued."""
import logging

from sqlmodel import Session, select

from app.models.workers import DeploymentRemoved, RetiredCapability
from app.services.workers import live
from app.services.workers.catalog import offers
from app.tables import IngestionRequest, PostprocessingRun, WorkerDeployment

logger = logging.getLogger(__name__)

RETIRED_RUN = "The pipeline was retired before the run started."
RETIRED_REQUEST = "The ingestor was retired before the request was processed."


def remove_deployment(engine, name: str, commit: bool = True) -> DeploymentRemoved:
    """Remove what a deployment declares, and fail the work still waiting for what nothing offers any more.
    Its workers should be stopped first: a live one declares it again."""
    with Session(engine) as session:
        deployment = session.exec(select(WorkerDeployment).where(WorkerDeployment.name == name).with_for_update()).one_or_none()
        if deployment is None:
            return DeploymentRemoved(deployment=name, removed=False)
        kind, names = deployment.kind, {capability["name"] for capability in deployment.capabilities}
        session.delete(deployment)
        session.flush()
        retired = _retire(session, kind, sorted(names - set(offers(session, kind))))
        _finish(session, commit, f"worker_deployment_removed deployment={name}", retired)
        return DeploymentRemoved(deployment=name, removed=True, retired=retired)


def retire_capability(engine, kind: str, name: str, commit: bool = True) -> list[RetiredCapability]:
    """Take one ingestor or pipeline out of every deployment and fail the work still waiting for it. A live
    worker that still offers it keeps it listed, and nothing is failed: stop or upgrade that worker first."""
    with Session(engine) as session:
        for deployment in session.exec(select(WorkerDeployment).where(WorkerDeployment.kind == kind).with_for_update()).all():
            kept = [capability for capability in deployment.capabilities if capability["name"] != name]
            if len(kept) != len(deployment.capabilities):
                deployment.capabilities = kept
                session.add(deployment)
        session.flush()
        retired = _retire(session, kind, [] if name in offers(session, kind) else [name])
        _finish(session, commit, f"worker_capability_retired kind={kind} name={name}", retired)
        return retired


def _retire(session: Session, kind: str, names: list[str]) -> list[RetiredCapability]:
    retired = []
    for name in names:
        if kind == "ingestion":
            waiting = session.exec(select(IngestionRequest).where(IngestionRequest.status == "requested", IngestionRequest.ingestion_class == name)).all()
            for request in waiting:
                request.status = "failed"
                request.warnings = [*request.warnings, {"code": "retired", "message": RETIRED_REQUEST, "ingestion_class": name}]
                session.add(request)
        else:
            waiting = session.exec(select(PostprocessingRun).where(PostprocessingRun.status == "requested", PostprocessingRun.pipeline == name)).all()
            for run in waiting:
                run.status, run.error, run.finished_at = "failed", RETIRED_RUN, live.now()
                session.add(run)
        retired.append(RetiredCapability(kind=kind, name=name, failed=len(waiting)))
    return retired


def _finish(session: Session, commit: bool, event: str, retired: list[RetiredCapability]) -> None:
    if not commit:
        session.rollback()
        return
    session.commit()
    logger.warning("%s retired=%s", event, ",".join(f"{item.name}:{item.failed}" for item in retired) or "-")
