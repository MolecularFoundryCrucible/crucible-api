import logging
from typing import Annotated, Literal, Optional

logger = logging.getLogger(__name__)

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.tables import (
    AssociatedFile,
    Dataset,
    IngestionRequest,
)
from app.config import require_feature
from app.utils.general import get_utc_datetime
from app.services.resources.pending_deletion import assert_not_pending_deletion, deletion_filter_for
from app.utils.sql_utils import offset_page
from app.services.resources.queries import select_readable_file
from app.services.resources.rows import touch_resource_modification_time
from app.models.datasets import AssociatedFileRead, AssociatedFileUpdate
from app.services.workers import outbox
from app.services.files.updates import apply_file_update
from app.services.workers.ingestors import ingest_warnings, require_offered
from app.models.ingestion import INGESTION_CLASS_PATTERN, IngestionRequestCreated, IngestWarning
from app.models.pagination import PaginatedResponse
from app.models.response_schemas import DownloadLinkRead, MessageResponse
from app.api.errors import STORAGE_NOT_CONFIGURED_RESPONSE, STORE_UNAVAILABLE_RESPONSE
from app.services.files.versions import trash_file
from app.services.files.multipart import now, replace_in_progress
from app.services.files.downloads import StorageLocationError, resolve_storage_object, signed_download
from app.storage import store_config

from app.auth.authentication import authorize_user
from app.auth.authorization import permission_filter, require_permission
from app.auth.permissions import Principal, Permission

router = APIRouter(tags=["files"])


def _get_af_with_read_access(session: Session, file_id: str, principal) -> tuple[AssociatedFile, Dataset]:
    """Fetch an AssociatedFile by mfid with its dataset; 404 when missing or unreadable."""
    row = session.exec(select_readable_file(file_id, principal)).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    return row


@router.get("/files", response_model=PaginatedResponse[AssociatedFileRead])
def list_files(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    sha256_hash: Optional[str] = Query(default=None),
):
    '''Returns a paginated list of files the requesting user is authorized to view.'''

    with Session(get_engine()) as session:
        auth_filter = permission_filter(auth_res, Dataset, Permission.READ)
        base_query = (
            select(AssociatedFile)
            .join(Dataset, Dataset.id == AssociatedFile.dataset_id)
            .filter(auth_filter)
            .where(deletion_filter_for(Dataset))
            .options(selectinload(AssociatedFile.dataset))
            .order_by(AssociatedFile.id)
        )
        if sha256_hash is not None:
            base_query = base_query.where(AssociatedFile.sha256_hash == sha256_hash)
        total, results = offset_page(session, base_query, limit, offset)
        items = [AssociatedFileRead.model_validate(af, update={"dataset_mfid": af.dataset.unique_id}) for af in results]
        return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.get("/files/{file_id}", response_model=AssociatedFileRead, responses={200: {"headers": {"ETag": {"description": "Content ETag of the file, the same value as the `etag` field; send it as `If-Match` when replacing the file", "schema": {"type": "string"}}}}})
def get_file(auth_res: Annotated[Principal, Depends(authorize_user)], file_id: str, response: Response):
    '''Returns a single file by its MFID, with its content ETag in the ETag header.'''

    with Session(get_engine()) as session:
        af, ds = _get_af_with_read_access(session, file_id, auth_res)
        read = AssociatedFileRead.model_validate(af, update={"dataset_mfid": ds.unique_id})
        response.headers["ETag"] = read.etag
        return read


@router.get("/files/{file_id}/download_link", response_model=DownloadLinkRead, responses={**STORAGE_NOT_CONFIGURED_RESPONSE, **STORE_UNAVAILABLE_RESPONSE, 409: {"description": "Stored file location is outside the file's own dataset or an allowed bucket: `{\"detail\": {\"code\": \"storage_location_invalid\", \"reason\": ..., \"message\": ...}}`"}})
def get_file_download_link(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    file_id: str,
    disposition: Annotated[
        Literal["attachment", "inline"],
        Query(description="attachment (default) makes browsers save the file; inline asks them to display it when they can. Script-capable types (HTML, SVG, XML, +xml types, XSL) are always served as attachments."),
    ] = "attachment",
):
    '''Returns a signed download URL (1-hour expiry) for a single file.
    Returns url=None for catalog-only files.'''

    with Session(get_engine()) as session:
        af, ds = _get_af_with_read_access(session, file_id, auth_res)

        if not af.is_stored:
            return {"url": None, "expires_in": None}

        generation = af.storage_version
        filename = af.filename
        file_mfid = af.mfid
        store_id = af.store_id
        dataset_mfid = ds.unique_id
        storage_path = af.storage_path

    url, expires_in = signed_download(file_mfid, dataset_mfid, storage_path, generation, filename, disposition, store_id)
    return {"url": url, "expires_in": expires_in}


@router.patch("/files/{file_id}", response_model=AssociatedFileRead)
def update_file(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    file_id: str,
    updates: AssociatedFileUpdate,
):
    '''Partially updates a file record. Requires write access to the parent dataset.'''

    with Session(get_engine()) as session:
        af, ds = _get_af_with_read_access(session, file_id, auth_res)
        require_permission(session, auth_res, ds.unique_id, Permission.EDIT)
        assert_not_pending_deletion(session, ds.unique_id)

        apply_file_update(session, af, updates.model_dump(exclude_unset=True))
        session.add(af)
        touch_resource_modification_time(session, ds.unique_id)
        session.commit()
        session.refresh(af)
        return AssociatedFileRead.model_validate(af, update={"dataset_mfid": ds.unique_id})


@router.delete("/files/{file_id}", response_model=MessageResponse, responses={409: {"description": "The dataset is pending deletion (`pending_deletion`), or a replacement of the file is in progress (`replace_in_progress`, with its `upload_id`)"}})
def delete_file(auth_res: Annotated[Principal, Depends(authorize_user)], file_id: str):
    '''Deletes a file and its ingestion requests. Requires admin on the parent dataset. Stored content
    is kept for FILE_VERSION_RETENTION_DAYS, during which the file can be restored with its ingestion
    requests (`POST /datasets/{dataset_mfid}/deleted_files/{file_mfid}/restore`).'''

    with Session(get_engine()) as session:
        af, ds = _get_af_with_read_access(session, file_id, auth_res)
        require_permission(session, auth_res, ds.unique_id, Permission.DELETE)
        assert_not_pending_deletion(session, ds.unique_id)
        # Locked and read again: a replace completing meanwhile repoints the file, and its new object must be trashed.
        af = session.exec(select(AssociatedFile).where(AssociatedFile.id == af.id).with_for_update().execution_options(populate_existing=True)).one_or_none()
        if af is None:
            raise HTTPException(status_code=404, detail="File not found")
        replacing = replace_in_progress(session, af.mfid)
        if replacing is not None:
            raise HTTPException(status_code=409, detail={"code": "replace_in_progress", "upload_id": replacing.upload_id, "message": "A replacement of this file is in progress; abort it first"})
        trash_file(session, af, ds.unique_id, now())

        for ir in session.exec(
            select(IngestionRequest).where(IngestionRequest.file_mfid == af.mfid)
        ).all():
            session.delete(ir)

        session.delete(af)
        touch_resource_modification_time(session, ds.unique_id)
        session.commit()
        return {"message": f"File {file_id} deleted"}


# ingestion
@router.post("/files/{file_id}/ingest", response_model=IngestionRequestCreated, responses={422: {"description": "No ingestion worker offers the named ingestor: `{\"detail\": {\"code\": \"unknown_ingestor\", \"ingestion_class\": ..., \"message\": ..., \"ingestors\": [...]}}`; without one (Auto-detect) the request is never refused for this"}, 501: {"description": "Ingestion is not enabled on this server (`feature_disabled`, only for `status=requested`) or file storage is not configured (`storage_not_configured`)"}, 503: {"description": "The file's store is not available (`store_unavailable`, with `store_id`)"}, 409: {"description": "Stored file location is outside the file's own dataset or an allowed bucket: `{\"detail\": {\"code\": \"storage_location_invalid\", \"reason\": ..., \"message\": ...}}`"}})
def create_file_ingestion_request(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    file_id: str,
    ingestion_class: Optional[str] = Query(None, pattern=INGESTION_CLASS_PATTERN, description="An ingestor name, such as one from GET /ingestors"),
    status: Literal['requested', 'not_requested'] = 'requested'
):
    '''
    Creates an ingestion request for a file, scoped to the specified dataset.
    Returns error if the dataset associated with the file is not found, or the user does not have access.
    Requires write access to the dataset.

    Only 'requested' (dispatch to the ingestion queue) and 'not_requested' (record
    the file without dispatching) may be set here. Terminal states are written
    afterwards via PATCH /ingestion_requests/{request_id}.
    '''

    if status == "requested":
        require_feature("ingestion")

    with Session(get_engine()) as session:
        af, ds = _get_af_with_read_access(session, file_id, auth_res)
        require_permission(session, auth_res, ds.unique_id, Permission.CREATE)
        assert_not_pending_deletion(session, ds.unique_id)

        if not af.is_stored:
            raise HTTPException(
                status_code=400,
                detail=f"Ingestion is not supported for storage_backend='{af.storage_backend}' files.",
            )

        if not af.storage_path:
            raise HTTPException(status_code=404, detail="File not found in storage")
        try:
            resolve_storage_object(store_config(af.store_id), af.storage_path, af.storage_version, ds.unique_id)
        except StorageLocationError as error:
            logger.warning("file_location_rejected file=%s dataset=%s reason=%s", af.mfid, ds.unique_id, error.reason)
            raise HTTPException(status_code=409, detail=error.detail()) from None
        if status == "requested" and ingestion_class:
            require_offered(session, ingestion_class)
        ingestion_request = IngestionRequest(
            dataset_mfid=ds.unique_id,
            file_mfid=af.mfid,
            file_to_upload=af.storage_path,
            ingestion_class=ingestion_class,
            time_created=get_utc_datetime(),
            status=status,
        )
        warnings = ingest_warnings(session, ingestion_class, af.storage_path.partition("/")[0]) if status == "requested" else []
        ingestion_request.warnings = [warning.model_dump(exclude_none=True) for warning in warnings]
        session.add(ingestion_request)
        session.commit()
        ir_id = ingestion_request.id

    if status == "requested" and not outbox.publish(get_engine(), IngestionRequest, ir_id):
        warnings.append(IngestWarning(code="queue_deferred", message="The message queue did not take the request now; it is sent again automatically"))

    with Session(get_engine()) as session:
        created = session.exec(select(IngestionRequest).where(IngestionRequest.id == ir_id)).one()
        if len(warnings) > len(created.warnings):
            created.warnings = [warning.model_dump(exclude_none=True) for warning in warnings]
            session.add(created)
            session.commit()
            session.refresh(created)
        for warning in warnings:
            logger.warning("ingest_warning request=%s code=%s ingestor=%s bucket=%s", ir_id, warning.code, warning.ingestion_class or "-", warning.bucket or "-")
        return IngestionRequestCreated.model_validate(created)
