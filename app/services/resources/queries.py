"""Selecting records the caller may see, and small lookups routes share."""

from fastapi import HTTPException
from sqlalchemy import join
from sqlmodel import select

from app.tables import AssociatedFile, Dataset, DatasetKeywordLink, Keyword
from app.services.resources.pending_deletion import deletion_filter_for


def select_active(resource_model, mfid, *columns, principal=None):
    """Select the record named `mfid` unless it has an active deletion request; with a principal,
    also unless that principal cannot read it. For filters, traversals, and lists."""
    query = select(*(columns or (resource_model,))).where(resource_model.unique_id == mfid).where(deletion_filter_for(resource_model))
    if principal is not None:
        from app.auth.authorization import permission_filter
        from app.auth.permissions import Permission
        query = query.where(permission_filter(principal, resource_model, Permission.READ))
    return query


def select_readable(resource_model, mfid, *columns, principal):
    """Select the record named `mfid` if `principal` can read it, even while it has an active
    deletion request. For exact lookups of a record and its own content."""
    from app.auth.authorization import permission_filter
    from app.auth.permissions import Permission
    return select(*(columns or (resource_model,))).where(resource_model.unique_id == mfid).where(permission_filter(principal, resource_model, Permission.READ))


def select_readable_file(file_mfid, principal):
    """Select (AssociatedFile, Dataset) for `file_mfid` if `principal` can read its dataset."""
    from app.auth.authorization import permission_filter
    from app.auth.permissions import Permission
    return (
        select(AssociatedFile, Dataset)
        .join(Dataset, Dataset.id == AssociatedFile.dataset_id)
        .where(AssociatedFile.mfid == file_mfid)
        .where(permission_filter(principal, Dataset, Permission.READ))
    )


def dataset_or_404(session, mfid: str) -> Dataset:
    """The dataset with this MFID, or 404 "Dataset not found"."""
    dataset = session.exec(select(Dataset).where(Dataset.unique_id == mfid)).one_or_none()
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found")
    return dataset


def file_named(session, dataset_id: int, filename: str) -> AssociatedFile | None:
    """The dataset's file with this filename, if any."""
    return session.exec(select(AssociatedFile).where(AssociatedFile.dataset_id == dataset_id, AssociatedFile.filename == filename)).first()


def generate_kw_query(session, base_query, keyword_filter):

    keywords = session.exec(
        select(Keyword).where(Keyword.keyword.ilike(f"%{keyword_filter}%"))
    ).all()

    if not keywords:
        return []

    keyword_ids = [keyword.id for keyword in keywords]
    query = (
        base_query.select_from(
            join(DatasetKeywordLink, DatasetKeywordLink.dataset_id == Dataset.id)
        ).filter(DatasetKeywordLink.keyword_id.in_(keyword_ids))
    )
    return query
