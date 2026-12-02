from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from sqlmodel import Session

from app.api.dependencies import get_engine
from app.models.workers import WORKER_ID_PATTERN, WorkerKind, WorkerRead, WorkerRegister, WorkerRegistered
from app.services.workers import registry
from app.auth.authentication import authorize_user
from app.auth.permissions import PlatformRole, Principal

router = APIRouter(tags=["workers"])
WorkerId = Annotated[str, Path(pattern=WORKER_ID_PATTERN)]


def _require_service_account(principal: Principal) -> None:
    if not principal.is_service_account:
        raise HTTPException(status_code=403, detail="Only service accounts register workers")


@router.put("/workers/{worker_id}", response_model=WorkerRegistered, responses={409: {"description": "A live worker registered by another account has this id: `{\"detail\": {\"code\": \"worker_id_taken\", \"worker_id\": ..., \"message\": ...}}`"}})
def register_worker(worker_id: WorkerId, body: WorkerRegister, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Register a worker, or renew its registration: send it at startup and every `heartbeat_seconds`. It counts as live until `expires_at`. Requires a service account, of any platform role for kind ingestion and with the platform admin role for kind postprocessing, whose pipeline schemas decide which records a request may name.'''
    _require_service_account(auth_res)
    if body.kind == "postprocessing" and not auth_res.is_platform_admin:
        raise HTTPException(status_code=403, detail="Postprocessing workers register with a service account that has the platform admin role")
    return registry.register(get_engine(), auth_res, worker_id, body)


@router.delete("/workers/{worker_id}", status_code=204)
def deregister_worker(worker_id: WorkerId, auth_res: Annotated[Principal, Depends(authorize_user)]):
    '''Remove a worker's registration, as on a clean shutdown; succeeds when there is none. Requires a service account.'''
    _require_service_account(auth_res)
    registry.deregister(get_engine(), worker_id)
    return Response(status_code=204)


@router.get("/workers", response_model=list[WorkerRead])
def list_workers(auth_res: Annotated[Principal, Depends(authorize_user)], kind: Optional[WorkerKind] = None, live: Annotated[Optional[bool], Query(description="Only live workers (true), or only expired ones still kept (false)")] = None):
    '''Registered workers, live or seen in the last day, sorted by worker_id, with what they can do and their versions. Requires a platform administrator or support.'''
    if not (auth_res.is_platform_admin or auth_res.platform_role is PlatformRole.SUPPORT):
        raise HTTPException(status_code=403, detail="Not authorized")
    with Session(get_engine()) as session:
        return registry.list_workers(session, kind, live)
