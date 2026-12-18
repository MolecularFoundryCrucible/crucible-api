from typing import Any, Protocol

from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, select

from app.tables import Resource
from app.auth.authorization import access_selector_filter, resource_affiliation_filter, project_scope_filter
from app.auth.permissions import Principal
from app.services.resources.pending_deletion import deletion_filter_for
from app.services.resources.access import visibility_filter_for


class ResourceScopeParams(Protocol):
    accessible_to_user: list[str] | None
    accessible_to_project: list[str] | None
    affiliation: list | None
    visibility: str
    project_scope: Any
    project_mfid_is_null: bool | None

    def normalized_time(self, field_name: str): ...


def resource_time_predicates(params, key_column) -> list:
    """The creation_time_* and modification_time_* bounds on the Resource row of the record key_column identifies."""
    predicates = []
    for parameter, attribute, comparison in (
        ("creation_time_gte", Resource.creation_time, lambda left, right: left >= right),
        ("creation_time_lte", Resource.creation_time, lambda left, right: left <= right),
        ("modification_time_gte", Resource.modification_time, lambda left, right: left >= right),
        ("modification_time_lte", Resource.modification_time, lambda left, right: left <= right),
    ):
        value = params.normalized_time(parameter)
        if value is not None:
            column = select(attribute).where(Resource.mfid == key_column).correlate_except(Resource).scalar_subquery()
            predicates.append(comparison(column, value))
    return predicates


def resource_scope_predicates(
    session: Session,
    principal: Principal,
    model,
    params: ResourceScopeParams,
    project_mfid: str | None,
) -> tuple[ColumnElement[bool], ...]:
    predicates = [
        access_selector_filter(
            session,
            principal,
            model,
            user_refs=params.accessible_to_user,
            project_refs=params.accessible_to_project,
        ),
        deletion_filter_for(model),
    ]
    if params.affiliation:
        predicates.append(resource_affiliation_filter(principal, model, params.affiliation))
    if params.visibility != "all":
        predicates.append(visibility_filter_for(model, params.visibility))
    for parameter, column, comparison in (
        ("creation_time_gte", Resource.creation_time, lambda left, right: left >= right),
        ("creation_time_lte", Resource.creation_time, lambda left, right: left <= right),
        ("modification_time_gte", Resource.modification_time, lambda left, right: left >= right),
        ("modification_time_lte", Resource.modification_time, lambda left, right: left <= right),
    ):
        value = params.normalized_time(parameter)
        if value is not None:
            predicates.append(comparison(column, value))
    project = None
    if project_mfid is not None:
        project = project_scope_filter(
            session,
            principal,
            model,
            project_mfid,
            params.project_scope or "assigned",
        )
    if (predicate := field_filter(project, model.project_mfid, params.project_mfid_is_null)) is not None:
        predicates.append(predicate)
    return tuple(predicates)


def field_filter(match, column, is_null: bool | None):
    """One field's filter: `match` (its values, OR), plus rows without a value when is_null is true;
    is_null=false keeps only rows with a value. None when the field is not filtered."""
    if is_null is None:
        return match
    if is_null:
        return column.is_(None) if match is None else or_(match, column.is_(None))
    return column.is_not(None) if match is None else and_(match, column.is_not(None))


def any_value(column, values):
    return column.in_(values) if values else None
