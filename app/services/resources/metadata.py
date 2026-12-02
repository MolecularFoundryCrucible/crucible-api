import hashlib
import json
from typing import Literal

from fastapi import HTTPException, Response
from sqlalchemy.orm import attributes
from sqlmodel import Session, select

from app.auth.authorization import require_permission
from app.auth.permissions import Permission, Principal
from app.models.datasets import ScientificMetadataBinaryRead
from app.tables import Resource, ScientificMetadataBinary
from app.utils.general import get_utc_datetime, if_match_satisfied

WriteMode = Literal["create", "replace", "merge"]


def metadata_etag(document: dict) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), default=str)
    return '"m' + hashlib.sha256(canonical.encode()).hexdigest()[:32] + '"'


def metadata_response(mfid: str, document: dict, response: Response) -> ScientificMetadataBinaryRead:
    response.headers["ETag"] = metadata_etag(document)
    return ScientificMetadataBinaryRead(unique_id=mfid, scientific_metadata=document)


def stored_metadata(session: Session, mfid: str) -> ScientificMetadataBinary | None:
    return session.exec(select(ScientificMetadataBinary).where(ScientificMetadataBinary.unique_id == mfid)).one_or_none()


def merge_metadata(stored: dict, updates: dict) -> dict:
    """Objects merge key by key at every depth; any other value, a list or null included, replaces the
    stored one. Unlike RFC 7396, null is stored rather than deleting the key, since ingestors send real nulls."""
    merged = dict(stored)
    for key, value in updates.items():
        current = merged.get(key)
        merged[key] = merge_metadata(current, value) if isinstance(current, dict) and isinstance(value, dict) else value
    return merged


def write_metadata_document(engine, principal: Principal, mfid: str, body: dict, mode: WriteMode, if_match: str | None) -> dict:
    """Create, replace or merge a resource's scientific metadata under a lock on its Resource row, so
    concurrent writes apply one after another; 412 when If-Match names another version of the document."""
    with Session(engine) as session:
        resource = session.exec(select(Resource).where(Resource.mfid == mfid).with_for_update()).one_or_none()
        if resource is None:
            raise HTTPException(status_code=404, detail="Resource not found")
        require_permission(session, principal, mfid, Permission.CREATE if mode == "create" else Permission.EDIT)

        row = stored_metadata(session, mfid)
        stored = row.scientific_metadata if row else {}
        current = metadata_etag(stored)
        if not if_match_satisfied(if_match, current):
            raise HTTPException(status_code=412, detail={"code": "etag_mismatch", "etag": current, "message": "Metadata changed since the given ETag"})
        if mode == "create" and stored:
            raise HTTPException(status_code=409, detail="Metadata already exists. Use overwrite=true to replace it, or PATCH to merge.")

        document = merge_metadata(stored, body) if mode == "merge" else body
        if row is None:
            row = ScientificMetadataBinary(unique_id=mfid, scientific_metadata=document)
        else:
            row.scientific_metadata = document
            attributes.flag_modified(row, "scientific_metadata")
        session.add(row)
        resource.modification_time = get_utc_datetime()
        session.commit()
        session.refresh(row)
        return row.scientific_metadata
