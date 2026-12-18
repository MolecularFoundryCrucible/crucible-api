from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlmodel import Session

from app.api.dependencies import get_engine
from app.auth.authorization import require_platform_admin
from app.models.workers import WORKER_ID_PATTERN, DeploymentRemoved, WorkerDeploymentRead, WorkerKind, WorkerRead, WorkerRegister, WorkerRegistered
from app.services.workers import registry, retirement
from app.auth.authentication import authorize_user
from app.auth.permissions import PlatformRole, Principal

router = APIRouter(tags=["workers"])
WorkerId = Annotated[str, Path(pattern=WORKER_ID_PATTERN)]


def _require_service_account(principal: Principal) -> None:
    if not principal.is_service_account:
        raise HTTPException(status_code=403, detail="Only service accounts register workers")


@router.put("/workers/{worker_id}", response_model=WorkerRegistered, responses={409: {"description": "A live worker registered by another account has this id (`worker_id_taken`), the deployment belongs to another account (`deployment_taken`), or the deployment is of another kind (`deployment_kind_mismatch`): `{\"detail\": {\"code\": ..., \"message\": ...}}`"}})
def register_worker(worker_id: WorkerId, body: WorkerRegister, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Register a worker, or renew its registration: send it at startup and every `heartbeat_seconds`. It counts as live until `expires_at`. With `deployment`, a worker that is new or declares something different replaces what the deployment declares, which stays offered while its workers are scaled to zero. Requires a service account, of any platform role for kind ingestion and with the platform admin role for kind postprocessing, whose pipeline schemas decide which records a request may name.'''
    _require_service_account(auth_res)
    if body.kind == "postprocessing" and not auth_res.is_platform_admin:
        raise HTTPException(status_code=403, detail="Postprocessing workers register with a service account that has the platform admin role")
    return registry.register(get_engine(), auth_res, worker_id, body)


@router.get("/workers/deployments", response_model=list[WorkerDeploymentRead])
def list_worker_deployments(auth_res: Annotated[Principal, Depends(authorize_user)], kind: Optional[WorkerKind] = None):
    '''The deployments of workers, sorted by name: what each declared when one of its workers last started or changed, and how many of its workers are live now; none is normal for a deployment that scales to zero. Requires a platform administrator or support.'''
    _require_admin_or_support(auth_res)
    with Session(get_engine()) as session:
        return registry.list_deployments(session, kind)


@router.get("/workers/deployments/{name}", response_model=WorkerDeploymentRead, responses={404: {"description": "No such deployment (`unknown_deployment`)"}})
def get_worker_deployment(name: WorkerId, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''One deployment of workers, as listed by `GET /workers/deployments`. Requires a platform administrator or support.'''
    _require_admin_or_support(auth_res)
    with Session(get_engine()) as session:
        deployment = registry.get_deployment(session, name)
    if deployment is None:
        raise HTTPException(status_code=404, detail={"code": "unknown_deployment", "deployment": name, "message": f"No deployment {name}"})
    return deployment


@router.delete("/workers/deployments/{name}", response_model=DeploymentRemoved)
def remove_worker_deployment(name: WorkerId, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Remove a deployment of workers that is no longer deployed, after stopping its workers. Its ingestors and pipelines that no other deployment declares and no live worker offers are retired: requests and runs still waiting for them fail. Succeeds when there is no such deployment. Requires a platform administrator.'''
    require_platform_admin(auth_res)
    return retirement.remove_deployment(get_engine(), name)


@router.delete("/workers/{worker_id}", status_code=204)
def deregister_worker(worker_id: WorkerId, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Remove a worker's registration, as on a clean shutdown; succeeds when there is none. What its deployment declares stays. Requires the service account that registered the worker, or one with the platform admin role; for any other the call changes nothing.'''
    _require_service_account(auth_res)
    registry.deregister(get_engine(), auth_res, worker_id)
    return Response(status_code=204)


@router.get("/workers", response_model=list[WorkerRead])
def list_workers(auth_res: Annotated[Principal, Depends(authorize_user)], kind: Optional[WorkerKind] = None, live: Annotated[Optional[bool], Query(description="Only live workers (true), or only expired ones still kept (false)")] = None):
    '''Registered workers, live or seen in the last day, sorted by worker_id, with what they can do and their versions. Requires a platform administrator or support.'''
    _require_admin_or_support(auth_res)
    with Session(get_engine()) as session:
        return registry.list_workers(session, kind, live)


def _require_admin_or_support(principal: Principal) -> None:
    if not (principal.is_platform_admin or principal.platform_role is PlatformRole.SUPPORT):
        raise HTTPException(status_code=403, detail="Not authorized")
