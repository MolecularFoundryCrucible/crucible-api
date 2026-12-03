import logging
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.api.path_params import DatasetMfid
from app.utils.general import get_utc_datetime
from app.tables import Dataset, PostprocessingRun
from app.models.pagination import PaginatedResponse
from app.models.pipelines import PipelineRead, PostprocessingRunRead, PostprocessingRunStatus, PostprocessingRunUpdate, PostprocessRequest
from app.services.workers import pipelines
from app.services.workers.postprocessing import start_postprocessing_run
from app.auth.authentication import authorize_user
from app.auth.authorization import permission_filter, require_permission
from app.auth.permissions import Permission, Principal
from app.services.resources.pending_deletion import deletion_filter_for
from app.utils.sql_utils import offset_page
from app.services.resources.queries import select_active, select_readable

logger = logging.getLogger(__name__)
router = APIRouter(tags=["postprocessing"])

FINISHED = {"completed", "failed"}


def _run_with_access(session, principal, run_id, permission):
    run = session.get(PostprocessingRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Postprocessing run not found")
    if session.exec(select_readable(Dataset, run.dataset_mfid, Dataset.id, principal=principal)).first() is None:
        raise HTTPException(status_code=404, detail="Postprocessing run not found")
    if permission is not Permission.READ:
        require_permission(session, principal, run.dataset_mfid, permission)
    return run


@router.get("/pipelines", response_model=List[PipelineRead])
def list_pipelines(auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''List the pipelines that can postprocess a dataset: those a deployment of postprocessing workers declares, whether or not its workers run now, and those a live worker offers. Each comes with the parameters it accepts, the deployments that declare it and whether a worker offering it runs now.'''
    with Session(get_engine()) as session:
        return [
            PipelineRead(name=row.name, description=row.description, parameters_schema=row.parameters_schema, deployments=offer.deployments, running=offer.running, last_seen_at=offer.last_seen_at)
            for row, offer in pipelines.offered_pipelines(session)
        ]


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
