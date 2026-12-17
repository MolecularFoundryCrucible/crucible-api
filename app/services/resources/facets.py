"""Facet counts for the collection endpoints.

A facet counts the records its list endpoint would return under every filter except the
filters on the facet's own field: its value filter, its *_is_null filter and any default,
such as status=active for instruments. Access, visibility, affiliation, date and size
filters always apply. This is disjunctive faceting, as in Elasticsearch's post_filter,
Solr's tag and exclude, and Algolia: a facet lists the values its own filter can switch
to, which a multi-select or OR filter needs.
"""

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, exists, func, literal, or_
from sqlmodel import Session, select

from app.models.query_params import requested_owners
from app.services.users import owned_by_any
from app.auth.permissions import AccessGroupType
from app.config import ORCID_ISSUERS
from app.tables import (
    AccessGroup,
    Dataset,
    DatasetSampleLink,
    Instrument,
    Project,
    Resource,
    Sample,
    User,
    UserAccessGroupLink,
    UserIdentity,
)
from app.models.facets import (
    FacetBucket,
    FacetResponse,
    InstrumentFacetBucket,
    LeadFacetBucket,
    OwnerFacetBucket,
    ProjectFacetBucket,
)
from app.models.query_params import (
    DatasetFacetField,
    DatasetFacetQuery,
    FacetSort,
    InstrumentFacetField,
    InstrumentFacetQuery,
    ProjectFacetField,
    ProjectFacetQuery,
    ResourceFacetQuery,
    SampleFacetField,
    SampleFacetQuery,
    SortDirection,
)
from app.models.users import UserPublicRead
from app.services.resources.filters import any_value, field_filter, resource_scope_predicates
from app.utils.cursor_utils import CursorError, filter_fingerprint, new_cursor, validate_cursor
from app.services.resources.instruments import resolve_instrument_filter_mfids, resolve_instrument_mfids_to_references
from app.auth.permissions import Principal
from app.services.resources.projects import resolve_project_filter_mfid, resolve_project_mfids_to_references
from app.services.resources.queries import select_active


DATASET_FACET_COLUMNS = {
    DatasetFacetField.SESSION: Dataset.session_name,
    DatasetFacetField.MEASUREMENT: Dataset.measurement,
    DatasetFacetField.DATA_FORMAT: Dataset.data_format,
    DatasetFacetField.OWNER: User.unique_id,
    DatasetFacetField.INSTRUMENT: Dataset.instrument_mfid,
    DatasetFacetField.PROJECT: Dataset.project_mfid,
}

SAMPLE_FACET_COLUMNS = {
    SampleFacetField.SAMPLE_TYPE: Sample.sample_type,
    SampleFacetField.OWNER: User.unique_id,
    SampleFacetField.PROJECT: Sample.project_mfid,
}

DATASET_FACET_OWN_FILTERS = {
    DatasetFacetField.SESSION: ("session_name", "session_name_is_null"),
    DatasetFacetField.MEASUREMENT: ("measurement", "measurement_is_null"),
    DatasetFacetField.DATA_FORMAT: ("data_format", "data_format_is_null"),
    DatasetFacetField.OWNER: ("owner_ref", "owner_id", "owner_is_null", "owner_id_is_null"),
    DatasetFacetField.INSTRUMENT: ("instrument_id", "instrument_mfid", "instrument_mfid_is_null"),
    DatasetFacetField.PROJECT: ("project_id", "project_mfid", "project_mfid_is_null"),
}

SAMPLE_FACET_OWN_FILTERS = {
    SampleFacetField.SAMPLE_TYPE: ("sample_type", "sample_type_is_null"),
    SampleFacetField.OWNER: ("owner_ref", "owner_id", "owner_is_null", "owner_id_is_null"),
    SampleFacetField.PROJECT: ("project_id", "project_mfid", "project_mfid_is_null"),
}

INSTRUMENT_FACET_COLUMNS = {
    InstrumentFacetField.INSTRUMENT_TYPE: Instrument.instrument_type,
    InstrumentFacetField.LOCATION: Instrument.location,
    InstrumentFacetField.MANUFACTURER: Instrument.manufacturer,
    InstrumentFacetField.OWNER: User.unique_id,
    InstrumentFacetField.STATUS: Instrument.status,
}

COUNT_CURSOR_VALUE_PREFIX = "value:"


def _without_own_filters(params, own_filters):
    return params.model_copy(update=dict.fromkeys(own_filters[params.field]))


def _nonblank_sql(column):
    return func.nullif(func.trim(column), "")


def _facet_label_expression(field, column, owner_user_id_column):
    if field.value in ("owner", "lead"):
        first_name = func.coalesce(_nonblank_sql(User.first_name), "")
        last_name = func.coalesce(_nonblank_sql(User.last_name), "")
        full_name = _nonblank_sql(first_name + literal(" ") + last_name)
        return (
            func.coalesce(full_name, _nonblank_sql(User.username), column),
            (User, User.id == owner_user_id_column),
        )
    if field.value == "project":
        return (
            func.coalesce(
                _nonblank_sql(Project.title),
                _nonblank_sql(Project.project_id),
                column,
            ),
            (Project, Project.unique_id == column),
        )
    if field.value == "instrument":
        return (
            func.coalesce(
                _nonblank_sql(Instrument.instrument_name),
                _nonblank_sql(Instrument.instrument_id),
                column,
            ),
            (Instrument, Instrument.unique_id == column),
        )
    return column, None


def _facet_label_for_value(session: Session, field, value: str) -> str:
    if field.value in ("owner", "lead"):
        user = session.exec(select(User).where(User.unique_id == value)).one_or_none()
        if user is None:
            return value
        full_name = " ".join(
            part.strip()
            for part in (user.first_name, user.last_name)
            if part and part.strip()
        )
        return full_name or (user.username or "").strip() or value
    if field.value == "project":
        project = session.exec(select(Project).where(Project.unique_id == value)).one_or_none()
        if project is None:
            return value
        return (project.title or "").strip() or project.project_id.strip() or value
    if field.value == "instrument":
        instrument = session.exec(
            select(Instrument).where(Instrument.unique_id == value)
        ).one_or_none()
        if instrument is None:
            return value
        return (
            (instrument.instrument_name or "").strip()
            or (instrument.instrument_id or "").strip()
            or value
        )
    return value


def _facet_query_match(field, column, label_expression, facet_query: str):
    texts = [label_expression, cast(column, String)]
    if field.value in ("owner", "lead"):
        texts.append(User.username)
    elif field.value == "project":
        texts += [Project.project_id, Project.title]
    elif field.value == "instrument":
        texts += [Instrument.instrument_id, Instrument.instrument_name]

    def word_matches(word):
        conditions = [func.lower(text).contains(word, autoescape=True) for text in texts]
        if field.value in ("owner", "lead"):
            conditions.append(exists().where(
                UserIdentity.user_id == User.id,
                UserIdentity.issuer.in_(ORCID_ISSUERS),
                func.lower(UserIdentity.subject).contains(word, autoescape=True),
            ))
        return or_(*conditions)

    return and_(*(word_matches(word) for word in facet_query.lower().split()))


def _facet_page(
    session: Session,
    principal: Principal,
    params: ResourceFacetQuery,
    query,
    column,
    label_expression,
    kind: str,
):
    if params.facet_query:
        query = query.where(_facet_query_match(params.field, column, label_expression, params.facet_query))
    filters = filter_fingerprint(params.cursor_filters())
    cursor_sort = params.field.value
    if params.sort is not FacetSort.VALUE:
        cursor_sort = f"{params.field.value}:{params.sort.value}"
    bucket_count = func.count()
    label_key = func.lower(label_expression)
    if params.cursor is not None:
        try:
            cursor = validate_cursor(
                params.cursor,
                kind=kind,
                sort=cursor_sort,
                direction=params.direction.value,
                filters=filters,
                user_id=principal.user_id,
            )
        except CursorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if cursor is None or cursor.primary is None:
            raise HTTPException(status_code=422, detail="Invalid facet cursor")
        if params.sort is FacetSort.COUNT:
            try:
                cursor_count = int(cursor.primary)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="Invalid facet cursor") from exc
            if cursor_count < 1 or not cursor.unique_id.startswith(COUNT_CURSOR_VALUE_PREFIX):
                raise HTTPException(status_code=422, detail="Invalid facet cursor")
            cursor_value = cursor.unique_id[len(COUNT_CURSOR_VALUE_PREFIX):]
            count_after = (
                bucket_count > cursor_count
                if params.direction is SortDirection.ASC
                else bucket_count < cursor_count
            )
            query = query.having(or_(
                column.is_(None),
                count_after,
                and_(bucket_count == cursor_count, column > cursor_value),
            ))
        elif params.sort is FacetSort.LABEL:
            cursor_value = cursor.primary
            cursor_label_key = func.lower(
                _facet_label_for_value(session, params.field, cursor_value)
            )
            label_after = (
                label_key > cursor_label_key
                if params.direction is SortDirection.ASC
                else label_key < cursor_label_key
            )
            query = query.having(or_(
                column.is_(None),
                label_after,
                and_(label_key == cursor_label_key, column > cursor_value),
            ))
        else:
            value_after = (
                column > cursor.primary
                if params.direction is SortDirection.ASC
                else column < cursor.primary
            )
            query = query.having(or_(value_after, column.is_(None)))

    query = query.group_by(column, label_expression)
    if params.sort is FacetSort.COUNT:
        count_order = (
            bucket_count.asc()
            if params.direction is SortDirection.ASC
            else bucket_count.desc()
        )
        query = query.order_by(
            case((column.is_(None), 1), else_=0).asc(),
            count_order,
            column.asc(),
        )
    elif params.sort is FacetSort.LABEL:
        label_order = (
            label_key.asc()
            if params.direction is SortDirection.ASC
            else label_key.desc()
        )
        query = query.order_by(
            case((column.is_(None), 1), else_=0).asc(),
            label_order,
            column.asc(),
        )
    else:
        value_order = (
            column.asc().nulls_last()
            if params.direction is SortDirection.ASC
            else column.desc().nulls_last()
        )
        query = query.order_by(value_order)
    query = query.limit(params.limit + 1)
    rows = session.exec(query).all()
    has_more = len(rows) > params.limit
    rows = rows[:params.limit]
    next_cursor = None
    if has_more:
        last_value, last_count, _ = rows[-1]
        if last_value is None:
            raise RuntimeError("Null facet bucket must be last")
        next_cursor = new_cursor(
            kind=kind,
            sort=cursor_sort,
            direction=params.direction.value,
            primary=last_count if params.sort is FacetSort.COUNT else last_value,
            unique_id=(
                f"{COUNT_CURSOR_VALUE_PREFIX}{last_value}"
                if params.sort is FacetSort.COUNT
                else "bucket"
            ),
            filters=filters,
            user_id=principal.user_id,
        )
    return rows, next_cursor


def _person_buckets(session: Session, rows, bucket=OwnerFacetBucket, key="owner") -> list[FacetBucket]:
    values = [value for value, _, _ in rows if value is not None]
    people = {
        person.unique_id: UserPublicRead.model_validate(person)
        for person in session.exec(select(User).where(User.unique_id.in_(values))).all()
    } if values else {}
    return [
        bucket(value=value, label=label, count=count, **{key: people.get(value)})
        for value, count, label in rows
    ]


def _project_buckets(session: Session, rows) -> list[ProjectFacetBucket]:
    references = resolve_project_mfids_to_references(
        [value for value, _, _ in rows],
        session,
    )
    return [
        ProjectFacetBucket(value=value, label=label, count=count, project=references.get(value))
        for value, count, label in rows
    ]


def _instrument_buckets(session: Session, rows) -> list[InstrumentFacetBucket]:
    references = resolve_instrument_mfids_to_references(
        [value for value, _, _ in rows],
        session,
    )
    return [
        InstrumentFacetBucket(
            value=value,
            label=label,
            count=count,
            instrument=references.get(value),
        )
        for value, count, label in rows
    ]


def list_dataset_facets(
    session: Session,
    principal: Principal,
    params: DatasetFacetQuery,
) -> FacetResponse:
    column = DATASET_FACET_COLUMNS[params.field]
    label_expression, label_join = _facet_label_expression(params.field, column, Dataset.owner_user_id)
    query = (
        select(column, func.count(), label_expression.label("label"))
        .select_from(Dataset)
        .join(Resource, Resource.mfid == Dataset.unique_id, isouter=True)
    )
    if label_join is not None:
        query = query.join(*label_join, isouter=True)
    filters = _without_own_filters(params, DATASET_FACET_OWN_FILTERS)
    project_mfid = resolve_project_filter_mfid(session, filters.project_id, filters.project_mfid)
    query = query.where(*resource_scope_predicates(session, principal, Dataset, filters, project_mfid))

    if filters.sample_mfid is not None:
        sample_id = session.exec(
            select_active(Sample, filters.sample_mfid, Sample.id, principal=principal)
        ).one_or_none()
        if sample_id is None:
            raise HTTPException(status_code=404, detail="Sample not found or access denied")
        query = query.where(
            exists()
            .where(
                DatasetSampleLink.sample_id == sample_id,
                DatasetSampleLink.dataset_id == Dataset.id,
            )
            .correlate(Dataset)
        )
    instrument_mfids = resolve_instrument_filter_mfids(session, filters.instrument_id, filters.instrument_mfid)
    owners = requested_owners(filters)
    for match, filter_column, is_null in (
        (any_value(Dataset.session_name, filters.session_name), Dataset.session_name, filters.session_name_is_null),
        (any_value(Dataset.measurement, filters.measurement), Dataset.measurement, filters.measurement_is_null),
        (any_value(Dataset.data_format, filters.data_format), Dataset.data_format, filters.data_format_is_null),
        (owned_by_any(session, Dataset.owner_user_id, owners) if owners else None, Dataset.owner_user_id, filters.owner_is_null),
        (any_value(Dataset.instrument_mfid, instrument_mfids), Dataset.instrument_mfid, filters.instrument_mfid_is_null),
    ):
        if (predicate := field_filter(match, filter_column, is_null)) is not None:
            query = query.where(predicate)
    if filters.size_gte is not None:
        query = query.where(Dataset.size >= filters.size_gte)
    if filters.size_lte is not None:
        query = query.where(Dataset.size <= filters.size_lte)

    rows, next_cursor = _facet_page(
        session,
        principal,
        params,
        query,
        column,
        label_expression,
        "dataset_facet",
    )
    if params.field is DatasetFacetField.OWNER:
        items = _person_buckets(session, rows)
    elif params.field is DatasetFacetField.PROJECT:
        items = _project_buckets(session, rows)
    elif params.field is DatasetFacetField.INSTRUMENT:
        items = _instrument_buckets(session, rows)
    else:
        items = [
            FacetBucket(value=value, label=label, count=count)
            for value, count, label in rows
        ]
    return FacetResponse(field=params.field.value, limit=params.limit, items=items, next_cursor=next_cursor)


def list_sample_facets(
    session: Session,
    principal: Principal,
    params: SampleFacetQuery,
) -> FacetResponse:
    column = SAMPLE_FACET_COLUMNS[params.field]
    label_expression, label_join = _facet_label_expression(params.field, column, Sample.owner_user_id)
    query = (
        select(column, func.count(), label_expression.label("label"))
        .select_from(Sample)
        .join(Resource, Resource.mfid == Sample.unique_id, isouter=True)
    )
    if label_join is not None:
        query = query.join(*label_join, isouter=True)
    filters = _without_own_filters(params, SAMPLE_FACET_OWN_FILTERS)
    project_mfid = resolve_project_filter_mfid(session, filters.project_id, filters.project_mfid)
    query = query.where(*resource_scope_predicates(session, principal, Sample, filters, project_mfid))

    if filters.dataset_mfid is not None:
        dataset_id = session.exec(
            select_active(Dataset, filters.dataset_mfid, Dataset.id, principal=principal)
        ).one_or_none()
        if dataset_id is None:
            raise HTTPException(status_code=404, detail="Dataset not found or access denied")
        query = query.where(
            exists()
            .where(
                DatasetSampleLink.dataset_id == dataset_id,
                DatasetSampleLink.sample_id == Sample.id,
            )
            .correlate(Sample)
        )
    owners = requested_owners(filters)
    for match, filter_column, is_null in (
        (any_value(Sample.sample_type, filters.sample_type), Sample.sample_type, filters.sample_type_is_null),
        (owned_by_any(session, Sample.owner_user_id, owners) if owners else None, Sample.owner_user_id, filters.owner_is_null),
    ):
        if (predicate := field_filter(match, filter_column, is_null)) is not None:
            query = query.where(predicate)

    rows, next_cursor = _facet_page(
        session,
        principal,
        params,
        query,
        column,
        label_expression,
        "sample_facet",
    )
    if params.field is SampleFacetField.OWNER:
        items = _person_buckets(session, rows)
    elif params.field is SampleFacetField.PROJECT:
        items = _project_buckets(session, rows)
    else:
        items = [
            FacetBucket(value=value, label=label, count=count)
            for value, count, label in rows
        ]
    return FacetResponse(field=params.field.value, limit=params.limit, items=items, next_cursor=next_cursor)


def list_instrument_facets(session: Session, principal: Principal, params: InstrumentFacetQuery, predicates) -> FacetResponse:
    column = INSTRUMENT_FACET_COLUMNS[params.field]
    label_expression, label_join = _facet_label_expression(params.field, column, Instrument.owner_user_id)
    query = select(column, func.count(), label_expression.label("label")).select_from(Instrument)
    if label_join is not None:
        query = query.join(*label_join, isouter=True)
    query = query.where(*predicates)
    rows, next_cursor = _facet_page(session, principal, params, query, column, label_expression, "instrument_facet")
    if params.field is InstrumentFacetField.OWNER:
        items = _person_buckets(session, rows)
    else:
        items = [FacetBucket(value=value, label=label, count=count) for value, count, label in rows]
    return FacetResponse(field=params.field.value, limit=params.limit, items=items, next_cursor=next_cursor)


def _caller_project_roles(principal: Principal):
    return (
        select(AccessGroup.group_name, UserAccessGroupLink.role)
        .join(UserAccessGroupLink, UserAccessGroupLink.accessgroup_id == AccessGroup.id)
        .join(User, User.id == UserAccessGroupLink.user_id)
        .where(AccessGroup.group_type == AccessGroupType.PROJECT.value, User.unique_id == principal.user_id)
        .subquery()
    )


def list_project_facets(session: Session, principal: Principal, params: ProjectFacetQuery, predicates) -> FacetResponse:
    if params.field is ProjectFacetField.LEAD:
        column = User.unique_id
        label_expression, label_join = _facet_label_expression(params.field, column, Project.lead_user_id)
    else:
        roles = _caller_project_roles(principal)
        column = roles.c.role
        label_expression, label_join = cast(column, String), (roles, roles.c.group_name == Project.unique_id)
    query = (
        select(column, func.count(), label_expression.label("label"))
        .select_from(Project)
        .join(*label_join, isouter=True)
        .where(*predicates)
    )
    rows, next_cursor = _facet_page(session, principal, params, query, column, label_expression, "project_facet")
    if params.field is ProjectFacetField.LEAD:
        items = _person_buckets(session, rows, LeadFacetBucket, "lead")
    else:
        items = [FacetBucket(value=value, label=label, count=count) for value, count, label in rows]
    return FacetResponse(field=params.field.value, limit=params.limit, items=items, next_cursor=next_cursor)
