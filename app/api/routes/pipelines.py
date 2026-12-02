import hashlib
import json
import logging
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.api.path_params import DatasetMfid
from app.config import require_feature
from app.general_utils import get_utc_datetime, is_valid_mfid
from app.tables import Dataset, PostprocessingRun, Sample
from app.models.pagination import PaginatedResponse
from app.models.pipelines import PipelineRead, PostprocessingRunRead, PostprocessingRunStatus, PostprocessingRunUpdate, PostprocessRequest
from app.services import outbox
from app.services import workers
from app.services.pipelines import parameter_errors, record_references
from app.utils.auth_utils import authorize_user, is_caller, permission_filter, require_permission
from app.utils.permissions import Permission, Principal
from app.utils.sql_utils import assert_not_pending_deletion, deletion_filter_for, offset_page, select_active, select_readable

logger = logging.getLogger(__name__)
router = APIRouter(tags=["postprocessing"])

FINISHED = {"completed", "failed"}


@router.get("/pipelines", response_model=List[PipelineRead])
def list_pipelines(auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''List the pipelines that can postprocess a dataset: those a postprocessing worker registered in the last 30 days, with the parameters each accepts and whether a worker offers it now.'''
    with Session(get_engine()) as session:
        live = workers.live_pipelines(session)
        return [
            PipelineRead(name=row.name, description=row.description, parameters_schema=row.parameters_schema, live=row.name in live, last_seen_at=row.last_seen_at)
            for row in workers.pipelines(session)
        ]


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
        if (pipeline := workers.pipeline(session, run.pipeline)) is not None:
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
        pipeline = workers.pipeline(session, pipeline_name)
        if pipeline is None:
            known = [row.name for row in workers.pipelines(session)]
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
        if pipeline.name not in workers.live_pipelines(session):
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


@router.post("/datasets/{dataset_mfid}/postprocess", response_model=PostprocessingRunRead, status_code=202,
             responses={404: {"description": "Dataset not found or not readable"},
                        403: {"description": "Caller is below contributor on the dataset"},
                        409: {"description": "The dataset has an active deletion request (`pending_deletion`), or the Idempotency-Key was already used for a different pipeline or parameters (`idempotency_key_reused`)"},
                        422: {"description": "Unknown pipeline (`unknown_pipeline`), parameters that do not match its schema (`invalid_parameters`), or a parameter naming a dataset or sample the caller cannot read (`invalid_record_reference`)"},
                        501: {"description": "Postprocessing is not enabled on this server (`feature_disabled`)"}})
def postprocess_dataset(dataset_mfid: DatasetMfid, body: PostprocessRequest, auth_res: Annotated[Principal, Depends(authorize_user)],
                        idempotency_key: Annotated[Optional[str], Header(min_length=1, max_length=128, description="Retries with the same key return the original run instead of starting another.")] = None):
    '''Queue a postprocessing run on a dataset. Requires contributor access. Each request starts a new run unless it repeats an Idempotency-Key. When the message queue does not take the run at once, it is returned with `published_at` null and sent again automatically.'''
    return start_postprocessing_run(auth_res, dataset_mfid, body.pipeline, body.parameters, idempotency_key)


@router.get("/postprocessing_runs", response_model=PaginatedResponse[PostprocessingRunRead])
def list_postprocessing_runs(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    dataset_mfid: Optional[str] = None,
    pipeline: Optional[str] = None,
    status: Optional[PostprocessingRunStatus] = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    '''List postprocessing runs on datasets the caller can read, newest first.'''
    with Session(get_engine()) as session:
        if dataset_mfid is not None and session.exec(select_active(Dataset, dataset_mfid, Dataset.id, principal=auth_res)).first() is None:
            raise HTTPException(status_code=404, detail="Dataset not found")
        query = (
            select(PostprocessingRun)
            .join(Dataset, Dataset.unique_id == PostprocessingRun.dataset_mfid)
            .where(permission_filter(auth_res, Dataset, Permission.READ))
            .where(deletion_filter_for(Dataset))
        )
        if dataset_mfid is not None:
            query = query.where(PostprocessingRun.dataset_mfid == dataset_mfid)
        if pipeline is not None:
            query = query.where(PostprocessingRun.pipeline == pipeline)
        if status is not None:
            query = query.where(PostprocessingRun.status == status)
        total, items = offset_page(session, query.order_by(PostprocessingRun.id.desc()), limit, offset)
        return PaginatedResponse(total=total, limit=limit, offset=offset, items=[PostprocessingRunRead.model_validate(item) for item in items])


def _run_with_access(session, principal, run_id, permission):
    run = session.get(PostprocessingRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Postprocessing run not found")
    if session.exec(select_readable(Dataset, run.dataset_mfid, Dataset.id, principal=principal)).first() is None:
        raise HTTPException(status_code=404, detail="Postprocessing run not found")
    if permission is not Permission.READ:
        require_permission(session, principal, run.dataset_mfid, permission)
    return run


@router.get("/postprocessing_runs/{run_id}", response_model=PostprocessingRunRead)
def get_postprocessing_run(run_id: int, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Return one postprocessing run. Requires read access to its dataset.'''
    with Session(get_engine()) as session:
        return _run_with_access(session, auth_res, run_id, Permission.READ)


@router.patch("/postprocessing_runs/{run_id}", response_model=PostprocessingRunRead,
              responses={409: {"description": "The run already finished (`run_finished`)"}})
def update_postprocessing_run(run_id: int, body: PostprocessingRunUpdate, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Report a run's progress: running, completed, or failed with an error. Requires edit access to its dataset.'''
    with Session(get_engine()) as session:
        run = _run_with_access(session, auth_res, run_id, Permission.EDIT)
        if run.status in FINISHED:
            raise HTTPException(status_code=409, detail={"code": "run_finished", "message": f"Run already {run.status}"})
        now = get_utc_datetime()
        run.status = body.status
        run.error = body.error if body.status == "failed" else None
        if run.started_at is None:
            run.started_at = now
        if body.status in FINISHED:
            run.finished_at = now
        session.add(run)
        session.commit()
        session.refresh(run)
        return run
