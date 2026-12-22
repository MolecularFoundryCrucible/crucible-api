"""Records with an active (pending or approved) deletion request: the guards that refuse changes and the filter that hides them."""

from fastapi import HTTPException
from sqlmodel import select

from app.tables import DeletionRequest, Resource


def get_active_deletion_request(session, resource_id: str):
    """Return the active (pending or approved) DeletionRequest for a resource, or None."""
    return session.exec(
        select(DeletionRequest)
        .where(DeletionRequest.resource_id == resource_id)
        .where(DeletionRequest.status.in_(["pending", "approved"]))
    ).first()


def assert_not_pending_deletion(session, mfid: str) -> None:
    active = get_active_deletion_request(session, mfid)
    if active is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "pending_deletion",
                "status": active.status,
                "message": f"'{mfid}' has an active deletion request (status: {active.status}) and cannot be changed.",
            },
        )


def assert_parent_accepts_assignment(session, parent_mfid: str, previous_mfid: str | None = None) -> None:
    """Refuse a parent pending deletion and share-lock its resource row until commit, so that while
    this assignment is in flight a deletion request on the parent cannot pass its blocker check and the
    parent cannot be published or made private. A move locks the previous parent as well."""
    parents = [mfid for mfid in (parent_mfid, previous_mfid) if mfid]
    session.exec(select(Resource.mfid).where(Resource.mfid.in_(parents)).order_by(Resource.mfid).with_for_update(read=True)).all()
    assert_not_pending_deletion(session, parent_mfid)


def deletion_filter_for(resource_model):
    """
    Returns a SQLAlchemy filter expression that excludes resources with an active
    (pending or approved) deletion request. Apply with .where(deletion_filter_for(Model)).
    """
    from sqlalchemy import exists
    return ~exists().where(
        DeletionRequest.resource_id == resource_model.unique_id,
        DeletionRequest.status.in_(["pending", "approved"])
    )
