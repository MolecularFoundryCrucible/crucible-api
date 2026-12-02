"""Starting postprocessing runs: the pipeline and its parameters, idempotent retries, warnings and queueing."""
import hashlib
import json
import logging
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.config import require_feature
from app.utils.general import get_utc_datetime, is_valid_mfid
from app.services.workers import outbox
from app.services.workers.pipelines import get_pipeline, list_pipelines, live_pipelines, parameter_errors, record_references
from app.tables import Dataset, PostprocessingRun, Sample
from app.auth.authorization import is_caller, require_permission
from app.auth.permissions import Permission, Principal
from app.services.resources.pending_deletion import assert_not_pending_deletion
from app.services.resources.queries import select_readable

logger = logging.getLogger(__name__)

# Runs recorded as failed when the broker refused them, before runs were sent again automatically.
QUEUE_FAILURE = "Could not queue the run"


def _queue(session, run: PostprocessingRun) -> PostprocessingRun:
    """Send the run now; if the broker does not take it, it stays requested and unsent, and
    messaging publish-pending sends it later."""
    if outbox.publish(get_engine(), PostprocessingRun, run.id):
        logger.info("postprocessing_run_requested run=%s pipeline=%s dataset=%s", run.id, run.pipeline, run.dataset_mfid)
    session.refresh(run)
    if run.published_at is None and not any(warning["code"] == "queue_deferred" for warning in run.warnings):
        _warn(run, "queue_deferred", "The message queue did not take the run now; it is sent again automatically")
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


def _warn(run: PostprocessingRun, code: str, message: str) -> None:
    run.warnings = [*run.warnings, {"code": code, "message": message}]
    if run.id is not None:
        logger.warning("postprocessing_warning run=%s code=%s pipeline=%s", run.id, code, run.pipeline)


def _check_references(session, principal: Principal, schema: dict, parameters: dict) -> None:
    for path, record, value in record_references(schema, parameters):
        model = Dataset if record == "dataset" else Sample
        if not is_valid_mfid(value) or session.exec(select_readable(model, value, model.id, principal=principal)).one_or_none() is None:
            raise HTTPException(status_code=422, detail={"code": "invalid_record_reference", "path": path, "record": record, "message": f"No readable {record} {value!r}"})


def _replay(session, principal: Principal, run: PostprocessingRun, fingerprint: str) -> PostprocessingRun:
    if run.request_fingerprint != fingerprint:
        raise HTTPException(status_code=409, detail={"code": "idempotency_key_reused", "message": "Idempotency key was already used for a different request", "run_id": run.id})
    if run.status == "failed" and run.error == QUEUE_FAILURE:
        if (pipeline := get_pipeline(session, run.pipeline)) is not None:
            _check_references(session, principal, pipeline.parameters_schema, run.parameters)
        run.status, run.error, run.finished_at, run.published_at = "requested", None, None, None
        session.add(run)
        session.commit()
        session.refresh(run)
    if run.status == "requested" and run.published_at is None:
        return _queue(session, run)
    return run


def start_postprocessing_run(principal: Principal, dataset_mfid: str, pipeline_name: str, parameters: dict, idempotency_key: Optional[str] = None) -> PostprocessingRun:
    require_feature("ingestion")
    fingerprint = hashlib.sha256(json.dumps({"pipeline": pipeline_name, "parameters": parameters}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with Session(get_engine()) as session:
        dataset = session.exec(select_readable(Dataset, dataset_mfid, principal=principal)).one_or_none()
        if dataset is None:
            raise HTTPException(status_code=404, detail="Dataset not found")
        require_permission(session, principal, dataset.unique_id, Permission.CREATE)
        assert_not_pending_deletion(session, dataset.unique_id)

        def previous():
            return session.exec(select(PostprocessingRun).where(
                is_caller(PostprocessingRun.requested_by_user_id, principal),
                PostprocessingRun.dataset_mfid == dataset.unique_id,
                PostprocessingRun.idempotency_key == idempotency_key,
            )).one_or_none()

        if idempotency_key is not None and (existing := previous()) is not None:
            return _replay(session, principal, existing, fingerprint)
        pipeline = get_pipeline(session, pipeline_name)
        if pipeline is None:
            known = [row.name for row in list_pipelines(session)]
            raise HTTPException(status_code=422, detail={"code": "unknown_pipeline", "message": f"Unknown pipeline '{pipeline_name}'", "pipelines": known})
        try:
            errors = parameter_errors(pipeline.parameters_schema, parameters)
            if not errors:
                _check_references(session, principal, pipeline.parameters_schema, parameters)
        except (RecursionError, ValueError) as error:
            errors = [{"path": [], "message": str(error) or type(error).__name__}]
        if errors:
            raise HTTPException(status_code=422, detail={"code": "invalid_parameters", "errors": errors})
        run = PostprocessingRun(dataset_mfid=dataset.unique_id, pipeline=pipeline.name, parameters=parameters, requested_by=principal.user_id,
                                requested_by_user_id=principal.internal_user_id, requested_at=get_utc_datetime(), idempotency_key=idempotency_key, request_fingerprint=fingerprint,
                                parameters_schema_hash=pipeline.schema_hash)
        if pipeline.name not in live_pipelines(session):
            _warn(run, "no_live_worker", f"No live postprocessing worker offers {pipeline.name}; the run is queued and starts when one does")
        session.add(run)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            existing = previous() if idempotency_key is not None else None
            if existing is None:
                raise
            return _replay(session, principal, existing, fingerprint)
        session.refresh(run)
        for warning in run.warnings:
            logger.warning("postprocessing_warning run=%s code=%s pipeline=%s", run.id, warning["code"], run.pipeline)
        return _queue(session, run)
