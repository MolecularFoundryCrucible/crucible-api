"""The shared Resource row every dataset, sample, project and instrument has."""

from fastapi import HTTPException
from sqlmodel import select

from app.build_info import version_stamp
from app.tables import Dataset, FileVersion, Resource, Sample
from app.utils.general import get_utc_datetime


def record_resource(session, mfid: str, resource_type: str, now=None) -> Resource:
    """Create or refresh the shared row every dataset, sample, project and instrument has, stamped
    with the API version writing it. Creation time is set once; modification time on every write."""
    now = now or get_utc_datetime()
    resource = session.exec(select(Resource).where(Resource.mfid == mfid)).first()
    if resource is None:
        resource = Resource(mfid=mfid, resource_type=resource_type, creation_time=now)
    resource.resource_type = resource_type
    resource.modification_time = now
    resource.created_with_api_version, resource.api_version_githash = version_stamp()
    session.add(resource)
    return resource


def lock_record(session, mfid: str) -> Dataset | Sample | None:
    """Lock a dataset or sample until commit and return it as it is now, or None when `mfid` names
    neither. Take it before locking the resource row or adding a grant, whose foreign key locks that
    row too: every write to a dataset or sample uses this order, so that no two of them deadlock."""
    for model in (Dataset, Sample):
        record = session.exec(select(model).where(model.unique_id == mfid).with_for_update().execution_options(populate_existing=True)).one_or_none()
        if record is not None:
            return record
    return None


def assert_mfid_available(session, mfid: str, resource_type: str) -> None:
    """Raise 409 if a client-supplied mfid already names any resource in the
    shared idtype table -- same-type or cross-type. Checked against the
    shared table, not just the caller's own, so a collision with a resource
    of a *different* type 409s here instead of reaching the add_or_update
    that creates the idtype row, which would silently flip the existing
    row's resource_type in place.

    resource_type is the kind being created now (e.g. "dataset"), used only
    to phrase the same-type message the way callers already expect.
    """
    existing = session.exec(select(Resource).where(Resource.mfid == mfid)).one_or_none()
    if existing is None:
        _refuse_deleted_dataset_with_kept_files(session, mfid)
        return
    if existing.resource_type == resource_type:
        raise HTTPException(status_code=409,
                            detail=f"{resource_type.capitalize()} '{mfid}' already exists. Use PATCH to update it.")
    raise HTTPException(status_code=409,
                        detail=f"'{mfid}' is already in use by a {existing.resource_type}.")


def _refuse_deleted_dataset_with_kept_files(session, mfid: str) -> None:
    """The files of a deleted dataset stay restorable by its MFID for FILE_VERSION_RETENTION_DAYS, so a
    new record must not take the MFID and with it those files."""
    kept = select(FileVersion.id).where(FileVersion.dataset_mfid == mfid, FileVersion.deleted_at.is_(None), FileVersion.restored_at.is_(None),
                                        FileVersion.delete_after > get_utc_datetime()).limit(1)
    if session.exec(kept).first() is not None:
        raise HTTPException(status_code=409, detail=f"'{mfid}' belonged to a deleted dataset whose files can still be restored, so it cannot be reused yet.")


def touch_resource_modification_time(session, mfid):
    """Bump Resource.modification_time for mfid to now, so clients polling
    modification_time_gte can detect that something about this resource changed
    (even if the change happened to a related object, e.g. a linked file or
    keyword, rather than the resource's own core fields).

    No-op (returns None) if no Resource row exists for mfid, so callers don't
    need to guard against not-yet-created or already-deleted resources.
    """
    resource = session.exec(select(Resource).where(Resource.mfid == mfid)).one_or_none()
    if resource is not None:
        resource.modification_time = get_utc_datetime()
        session.add(resource)
    return resource
