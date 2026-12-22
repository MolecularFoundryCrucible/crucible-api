from dataclasses import replace
from typing import Annotated, Any, List, Optional
from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import case, func, join
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.api.path_params import InstrumentRef, ServiceAccountRef, UserRef
from app.utils.general import get_utc_datetime
from app.models.access import EntryCapabilities
from app.models.access_groups import AccessGroupMemberRead
from app.tables import (
    AccessGroup, Instrument, Resource, ResourceSettings, ScientificMetadataBinary, User, UserAccessGroupLink)
from app.models.instrument import InstrumentCreate, InstrumentMembershipRole, InstrumentResponse, InstrumentUpdate
from app.models.pagination import PaginatedResponse
from app.models.facets import FacetResponse
from app.models.query_params import (
    InstrumentAffiliation, InstrumentDetailQuery, InstrumentFacetField, InstrumentFacetQuery, InstrumentFilterQuery,
    InstrumentListQuery, InstrumentSearchQuery, InstrumentStatus)
from app.services.resources.facets import list_instrument_facets
from app.services.resources.filters import field_filter, resource_time_predicates
from app.models.users import UserPublicRead
from app.models.resource_settings import InstrumentSettings, ResourceSettingsRead
from app.services.resources.capabilities import record_capabilities
from app.services.resources.settings import settings_response, update_settings
from app.services.instrument_members import (
    create_members_group, load_members, member_filter, member_link,
    require_members_group)
from app.services.resources.access import record_roles
from app.services.resources.details import ResourceDetailOptions, load_instrument_detail
from app.auth.authentication import authorize_user
from app.auth.authorization import fetch_acl_rows, require_grant, require_permission, require_platform_permission
from app.services.resources.pagination import (
    ResourcePaginationSpec, execute_resource_page, person_sort, prepare_resource_pagination)
from app.services.resources.instruments import assert_instrument_id_available, get_instrument_or_404
from app.auth.permissions import AccessGroupType, GroupMembership, Permission, PlatformPermission, Principal, Role, has_permission, may_view_members
from app.utils.search_utils import NAME_SEARCHES, name_search
from app.services.resources.rows import record_resource, touch_resource_modification_time
from app.utils.sql_utils import add_or_update
from app.services.resources.pending_deletion import assert_not_pending_deletion, deletion_filter_for
from app.models.query_params import requested_owners
from app.services.users import owned_by_any, owners_of, resolve_create_owner, resolve_service_account_reference, resolve_user_by_identifier
from app.services.resources.records import write_record, instrument_record

router = APIRouter(tags=["instruments"])


INSTRUMENT_PAGINATION = ResourcePaginationSpec(
    kind="instrument",
    unique_id_column=Instrument.unique_id,
    sorts={
        "instrument_id": func.lower(Instrument.instrument_id),
        "name": func.lower(Instrument.instrument_name),
        "created": Resource.creation_time,
        "updated": func.coalesce(Resource.modification_time, Resource.creation_time),
        "activity": Instrument.last_activity_at,
        "location": func.lower(Instrument.location),
        "owner": person_sort(Instrument.owner_user_id),
        "status": case({status.value: rank for rank, status in enumerate(InstrumentStatus)}, value=Instrument.status),
    },
    default_sort="created",
    default_direction="desc",
)

INSTRUMENT_FILTER_FIELDS = {
    "other_id",
    "other_id_source",
    "instrument_name",
    "model",
    "description",
}

INSTRUMENT_REPEATABLE_FILTERS = ("instrument_type", "location", "manufacturer", "status")




_AFFILIATION_ROLES = {
    InstrumentAffiliation.OWNER: (Role.OWNER,),
    InstrumentAffiliation.MAINTAINER: (Role.EDITOR, Role.ADMIN),
    InstrumentAffiliation.MEMBER: (Role.VIEWER, Role.EDITOR, Role.ADMIN, Role.OWNER),
}


def _instrument_affiliation_filter(principal, affiliation):
    roles = {role for value in affiliation for role in _AFFILIATION_ROLES[value]}
    return member_filter(principal.user_id, roles)


def _instrument_predicates(session, principal, params: InstrumentFilterQuery, exclude: InstrumentFacetField | None = None) -> list:
    """The GET /instruments filters, without the one on exclude, for that field's facet."""
    predicates = [deletion_filter_for(Instrument)]
    values = params.model_dump(mode="json")
    if params.instrument_id is None and params.mfid is None and params.status is None:
        values["status"] = [InstrumentStatus.ACTIVE.value]
    if exclude is not None:
        values[exclude.value] = values[f"{exclude.value}_is_null"] = None
    predicates += [
        func.lower(getattr(Instrument, key)) == value.lower().strip()
        for key, value in values.items()
        if key in INSTRUMENT_FILTER_FIELDS and value is not None
    ]
    for key in INSTRUMENT_REPEATABLE_FILTERS:
        column = getattr(Instrument, key)
        match = func.lower(column).in_([value.lower().strip() for value in values[key]]) if values[key] else None
        if (predicate := field_filter(match, column, values.get(f"{key}_is_null"))) is not None:
            predicates.append(predicate)
    if params.instrument_id is not None:
        predicates.append(func.lower(Instrument.instrument_id) == params.instrument_id.lower().strip())
    if params.mfid is not None:
        predicates.append(Instrument.unique_id.in_(params.mfid))
    if params.active_since is not None:
        predicates.append(Instrument.last_activity_at >= params.active_since)
    predicates += resource_time_predicates(params, Instrument.unique_id)
    if params.affiliation:
        predicates.append(_instrument_affiliation_filter(principal, params.affiliation))
    if exclude is not InstrumentFacetField.OWNER and (owners := requested_owners(params, values["owner"])):
        predicates.append(owned_by_any(session, Instrument.owner_user_id, owners))
    return predicates


def _instrument_capabilities(session, principal, instrument):
    return record_capabilities(session, principal, "instrument", instrument.unique_id)


def _instrument_response(instrument, resource=None, scientific_metadata=None, owner=None,
                         capabilities=None, members=None, role=None, include_owner=True):
    return InstrumentResponse.model_validate({
        **instrument.model_dump(exclude={"owner", "owner_user_id"}),
        "owner_orcid": owner.profile_orcid if owner else None,
        "owner": UserPublicRead.model_validate(owner) if owner and include_owner else None,
        "creation_time": resource.creation_time if resource else None,
        "modification_time": resource.modification_time if resource else None,
        "scientific_metadata": scientific_metadata,
        "capabilities": capabilities,
        "members": members,
        "role": role,
    })


def _instrument_members(session, principal, instrument):
    if not may_view_members(principal, fetch_acl_rows(session, instrument.unique_id)):
        return None
    return load_members(session, principal, instrument.unique_id)


def _instrument_owner(session, instrument) -> User | None:
    return owners_of(session, [instrument]).get(instrument.owner_user_id)


@router.get("/instruments", response_model=PaginatedResponse[InstrumentResponse])
def list_instruments(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[InstrumentListQuery, Query()],
    request: Request = None,
):
    '''
    Returns a paginated list of instruments filtered by any provided query parameters that
    match Instrument attributes. Matching is case-insensitive exact match.
    Use instrument_id for exact slug lookup. Other filterable fields include
    other_id, other_id_source, instrument_name, manufacturer,
    model, owner, location, description, instrument_type, status.
    instrument_type, location, manufacturer and status are repeatable with OR semantics; instrument_type_is_null
    and manufacturer_is_null match instruments without a value, also combined with values.
    Use owner_ref, repeatable, for an exact owner match; owner_id and owner are deprecated.
    Pass affiliation=owner to return only instruments authoritatively owned by the caller.
    Pass sort=instrument_id|name|created|updated|activity|location|owner with direction=asc|desc to change the order.
    Each item carries the caller's effective role on the instrument record in role.
    Pass include_total=false to omit the exact authorization-filtered count.
    Defaults to status=active; pass ?status=maintenance or ?status=decommissioned to see others.
    Exact instrument_id and mfid lookups search every status unless status is also provided.
    '''
    instrument_id = params.instrument_id
    include_metadata = params.include_metadata
    include_owner = params.include_owner
    include_total = params.include_total
    limit = params.limit
    cursor = params.cursor
    offset = params.offset
    pagination = prepare_resource_pagination(
        params=params,
        query_params=request.query_params if request is not None else {},
        spec=INSTRUMENT_PAGINATION,
        result_filters=params.normalized_result_filters(),
        user_id=auth_res.user_id,
    )

    with Session(get_engine()) as session:
        if include_metadata:
            statement = (
                select(Instrument, Resource, ScientificMetadataBinary)
                .join(Resource, Resource.mfid == Instrument.unique_id, isouter=True)
                .join(ScientificMetadataBinary, ScientificMetadataBinary.unique_id == Instrument.unique_id, isouter=True)
            )
        else:
            statement = select(Instrument, Resource).join(Resource, Resource.mfid == Instrument.unique_id, isouter=True)
        statement = statement.where(*_instrument_predicates(session, auth_res, params))

        total = (
            session.exec(select(func.count()).select_from(statement.with_only_columns(Instrument.id).subquery())).one()
            if include_total is not False
            else None
        )
        page = execute_resource_page(session, statement, pagination)
        rows = page.rows
        owners = owners_of(session, (row[0] for row in rows))
        roles = record_roles(session, auth_res, [row[0].unique_id for row in rows])

        items = []
        for row in rows:
            inst, ri = row[0], row[1]
            smb = row[2] if include_metadata else None
            items.append(_instrument_response(
                inst,
                ri,
                smb.scientific_metadata if smb else None,
                owners.get(inst.owner_user_id),
                _instrument_capabilities(session, auth_res, inst) if instrument_id is not None else None,
                _instrument_members(session, auth_res, inst) if params.include_members else None,
                role=roles.get(inst.unique_id),
                include_owner=include_owner,
            ))
        return PaginatedResponse(
            total=total,
            limit=limit,
            offset=offset if cursor is None else None,
            items=items,
            next_cursor=page.next_cursor,
        )


@router.get("/instruments/facets", response_model=FacetResponse)
def get_instrument_facets(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[InstrumentFacetQuery, Query()],
):
    '''
    Counts the instruments GET /instruments would list for each value of field.
    Each field is counted under every filter except its own, including the default status=active for field=status,
    so a facet lists the values its filter can switch to.
    '''
    with Session(get_engine()) as session:
        return list_instrument_facets(session, auth_res, params, _instrument_predicates(session, auth_res, params, exclude=params.field))


@router.get("/instruments/search", response_model=PaginatedResponse[InstrumentResponse])
def search_instruments(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[InstrumentSearchQuery, Query()],
):
    '''
    Search instruments by name, type, or manufacturer using fuzzy matching.
    Returns results ordered by match quality. Maximum 50 results.
    Use owner_ref, repeatable, for an exact owner match.
    '''
    with Session(get_engine()) as session:
        base = (
            select(Instrument, Resource)
            .join(Resource, Resource.mfid == Instrument.unique_id, isouter=True)
        )
        base = base.where(deletion_filter_for(Instrument))
        if params.status is not None:
            base = base.where(Instrument.status == params.status)
        if params.affiliation:
            base = base.where(_instrument_affiliation_filter(auth_res, params.affiliation))
        if owners := requested_owners(params):
            base = base.where(owned_by_any(session, Instrument.owner_user_id, owners))
        rows = session.exec(name_search(session, base, NAME_SEARCHES["instrument"], params.q, params.limit)).all()
        owners = owners_of(session, (inst for inst, _ in rows))
        items = [
            _instrument_response(inst, ri, owner=owners.get(inst.owner_user_id), include_owner=params.include_owner)
            for inst, ri in rows
        ]
        return PaginatedResponse(limit=params.limit, items=items)


@router.get("/instruments/{instrument_ref}", response_model=InstrumentResponse)
def read_instrument(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    instrument_ref: InstrumentRef,
    params: Annotated[InstrumentDetailQuery, Query()],
    response: Response,
):
    '''
    Returns the instrument with the provided unique ID, or 404 if not found.
    The owner identity is resolved by default. Pass include_owner=false to omit it.
    '''
    with Session(get_engine()) as session:
        instrument_mfid = get_instrument_or_404(session, instrument_ref).unique_id
        if instrument_ref != instrument_mfid:
            response.headers["Content-Location"] = f"/instruments/{instrument_mfid}"
        return load_instrument_detail(
            session,
            auth_res,
            instrument_mfid,
            options=ResourceDetailOptions(
                include_metadata=params.include_metadata,
                include_owner=params.include_owner,
                include_members=params.include_members,
            ),
        )


@router.post("/instruments", response_model=InstrumentResponse)
def create_instrument(auth_res: Annotated[Principal, Depends(authorize_user)], instrument: InstrumentCreate,
                      background_tasks: BackgroundTasks):
    '''
    Register a new instrument in the database.
    '''
    require_platform_permission(auth_res, PlatformPermission.CREATE_INSTRUMENT)
    user_unique_id = auth_res.user_id
    with Session(get_engine()) as session:
        assert_instrument_id_available(session, instrument.instrument_id)

        instrument_details = instrument.model_dump(exclude_unset=True)
        owner_user = resolve_create_owner(
            session,
            instrument_details.pop("owner", None),
            instrument_details.pop("owner_orcid", None),
            user_unique_id,
        )
        if (
            owner_user.unique_id != user_unique_id
            and not auth_res.may(PlatformPermission.CREATE_INSTRUMENT_FOR_OTHERS)
        ):
            raise HTTPException(
                status_code=403,
                detail="Only platform administrators may create an instrument on behalf of another user",
            )

        instrument_details["owner"] = owner_user.unique_id
        instrument_details["owner_user_id"] = owner_user.id
        db_instrument = Instrument(**instrument_details)
        session.add(db_instrument)
        session.flush()
        ri = record_resource(session, db_instrument.unique_id, "instrument")

        add_or_update(session, AccessGroup,
                      AccessGroup.group_name == db_instrument.unique_id,
                      group_name=db_instrument.unique_id,
                      group_type=AccessGroupType.INSTRUMENT.value)
        members = create_members_group(session, db_instrument.unique_id, owner_user)

        session.commit()
        caller = auth_res
        if auth_res.is_user(owner_user):
            caller = replace(auth_res, groups=auth_res.groups + (GroupMembership(
                id=members.id, group_name=members.group_name, role=Role.OWNER, group_type=members.group_type),))
        session.refresh(db_instrument)
        background_tasks.add_task(write_record, db_instrument.unique_id, instrument_record(db_instrument, ri, owner_user), user_unique_id, "create")
        return _instrument_response(
            db_instrument,
            ri,
            owner=owner_user,
            capabilities=_instrument_capabilities(session, caller, db_instrument),
        )


@router.patch("/instruments/{instrument_ref}", response_model=InstrumentResponse)
def update_instrument(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    instrument_ref: InstrumentRef,
    instrument_update: InstrumentUpdate,
    background_tasks: BackgroundTasks,
):
    '''
    Partially update an instrument record. Only provided fields are modified.
    '''
    user_unique_id = auth_res.user_id
    with Session(get_engine()) as session:
        instrument = get_instrument_or_404(session, instrument_ref)
        instrument_mfid = instrument.unique_id

        require_permission(session, auth_res, instrument_mfid, Permission.EDIT)

        update_data = instrument_update.model_dump(exclude_unset=True)
        if update_data.get("instrument_id"):
            assert_instrument_id_available(session, update_data["instrument_id"],
                                           exclude_unique_id=instrument_mfid)

        for key, value in update_data.items():
            setattr(instrument, key, value)

        ri = session.exec(select(Resource).where(Resource.mfid == instrument_mfid)).one_or_none()
        if ri:
            ri.modification_time = get_utc_datetime()

        session.add(instrument)
        session.commit()
        session.refresh(instrument)
        owner = _instrument_owner(session, instrument)
        background_tasks.add_task(write_record, instrument.unique_id, instrument_record(instrument, ri, owner), user_unique_id, "update")
        return _instrument_response(
            instrument,
            ri,
            owner=owner,
            include_owner=False,
            capabilities=_instrument_capabilities(session, auth_res, instrument),
        )


@router.post("/instruments/{instrument_ref}/status", response_model=InstrumentResponse)
def set_instrument_status(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    instrument_ref: InstrumentRef,
    status: InstrumentStatus,
    background_tasks: BackgroundTasks,
):
    """Change an instrument's lifecycle status.

    Requires editor. Any status may change to any other, including back from decommissioned.
    An instrument with datasets cannot be deleted, so decommissioning is how one is retired.
    """
    with Session(get_engine()) as session:
        instrument = get_instrument_or_404(session, instrument_ref)
        instrument_mfid = instrument.unique_id

        require_permission(session, auth_res, instrument_mfid, Permission.EDIT)

        instrument.status = status.value
        session.add(instrument)
        touch_resource_modification_time(session, instrument_mfid)
        session.commit()
        session.refresh(instrument)

        ri = session.exec(select(Resource).where(
            Resource.mfid == instrument_mfid)).one_or_none()
        owner = _instrument_owner(session, instrument)
        background_tasks.add_task(write_record, instrument.unique_id, instrument_record(instrument, ri, owner), auth_res.user_id, "update")
        return _instrument_response(
            instrument,
            ri,
            owner=owner,
            include_owner=False,
            capabilities=_instrument_capabilities(session, auth_res, instrument),
        )


def _get_instrument_operators(instrument_mfid: str, session, principal: Principal) -> List[AccessGroupMemberRead]:
    '''Query the instrument's operator group members, with what `principal` may do to each. No auth check.'''
    capabilities = EntryCapabilities(
        can_remove=has_permission(principal, fetch_acl_rows(session, instrument_mfid), Permission.MANAGE_ACL),
        can_change_role=False,
        assignable_roles=[],
    )
    rows = session.exec(
        select(User, UserAccessGroupLink.role)
        .select_from(join(AccessGroup, UserAccessGroupLink, UserAccessGroupLink.accessgroup_id == AccessGroup.id))
        .join(User, User.id == UserAccessGroupLink.user_id)
        .where(
            AccessGroup.group_name == instrument_mfid,
            AccessGroup.group_type == AccessGroupType.INSTRUMENT.value,
            User.is_service_account == True,
        )
    ).all()
    return [
        AccessGroupMemberRead.model_validate(user, update={"role": role or "unknown", "capabilities": capabilities})
        for user, role in rows
    ]


@router.get("/instruments/{instrument_ref}/service_accounts", response_model=List[AccessGroupMemberRead])
def list_instrument_service_accounts(
    instrument_ref: InstrumentRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
):
    '''
    List the service accounts bound to the instrument's operator group.
    Readable by anyone holding a role on the instrument other than through public
    access, and by callers whose platform role reads every record; each entry's
    can_remove is true only for callers who may unbind it (admin on the instrument).
    '''
    with Session(get_engine()) as session:
        instrument = get_instrument_or_404(session, instrument_ref)
        instrument_mfid = instrument.unique_id

        if not may_view_members(auth_res, fetch_acl_rows(session, instrument_mfid)):
            raise HTTPException(status_code=403, detail="Access denied")
        return _get_instrument_operators(instrument_mfid, session, auth_res)


@router.post("/instruments/{instrument_ref}/service_accounts/{service_account_ref}", response_model=List[AccessGroupMemberRead])
def add_instrument_service_account(
    instrument_ref: InstrumentRef,
    service_account_ref: ServiceAccountRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
):
    '''
    Bind a service account to an instrument's operator group, at admin standing.
    Requires admin on the instrument.
    '''
    with Session(get_engine()) as session:
        instrument = get_instrument_or_404(session, instrument_ref)
        instrument_mfid = instrument.unique_id

        require_permission(session, auth_res, instrument_mfid, Permission.MANAGE_ACL)

        sa = resolve_service_account_reference(session, service_account_ref)

        ag = add_or_update(session, AccessGroup,
                           AccessGroup.group_name == instrument_mfid,
                           group_name=instrument_mfid,
                           group_type=AccessGroupType.INSTRUMENT.value)
        session.flush()
        link = session.exec(
            select(UserAccessGroupLink)
            .where(UserAccessGroupLink.user_id == sa.id, UserAccessGroupLink.accessgroup_id == ag.id)
        ).one_or_none()
        if link is None:
            session.add(UserAccessGroupLink(user_id=sa.id, accessgroup_id=ag.id, role=Role.ADMIN.db_value))
        elif link.role != Role.ADMIN.db_value:
            link.role = Role.ADMIN.db_value
            session.add(link)
        session.commit()

        return _get_instrument_operators(instrument_mfid, session, auth_res)


@router.delete("/instruments/{instrument_ref}/service_accounts/{service_account_ref}", response_model=List[AccessGroupMemberRead])
def remove_instrument_service_account(
    instrument_ref: InstrumentRef,
    service_account_ref: ServiceAccountRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
):
    '''
    Unbind a service account from an instrument's operator group.
    Requires admin on the instrument.
    '''
    with Session(get_engine()) as session:
        instrument = get_instrument_or_404(session, instrument_ref)
        instrument_mfid = instrument.unique_id

        require_permission(session, auth_res, instrument_mfid, Permission.MANAGE_ACL)

        sa = resolve_service_account_reference(session, service_account_ref)

        ag = session.exec(select(AccessGroup).where(AccessGroup.group_name == instrument_mfid)).one_or_none()
        link = session.exec(
            select(UserAccessGroupLink)
            .where(UserAccessGroupLink.user_id == sa.id, UserAccessGroupLink.accessgroup_id == ag.id)
        ).one_or_none() if ag else None
        if link is None:
            raise HTTPException(
                status_code=404,
                detail=f"'{sa.unique_id}' is not bound to instrument '{instrument_mfid}'")
        session.delete(link)
        session.commit()

        return _get_instrument_operators(instrument_mfid, session, auth_res)


def _member_user(session, user_ref: str) -> User:
    user = resolve_user_by_identifier(session, user_ref)
    if user.is_service_account:
        raise HTTPException(status_code=422, detail="Service accounts are not instrument members; bind them with POST /instruments/{instrument_ref}/service_accounts/{service_account_ref}")
    return user


@router.get("/instruments/{instrument_ref}/users", response_model=PaginatedResponse[AccessGroupMemberRead])
def list_instrument_users(
    instrument_ref: InstrumentRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
):
    '''
    List the instrument's members, highest role first. Members read every dataset assigned to the instrument.
    Readable by members and callers whose platform role reads every record.
    '''
    with Session(get_engine()) as session:
        instrument_mfid = get_instrument_or_404(session, instrument_ref).unique_id
        if not may_view_members(auth_res, fetch_acl_rows(session, instrument_mfid)):
            raise HTTPException(status_code=403, detail="Access denied")
        members = load_members(session, auth_res, instrument_mfid)
        return PaginatedResponse(total=len(members), limit=limit, offset=offset, items=members[offset:offset + limit])


@router.post("/instruments/{instrument_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def add_instrument_user(
    instrument_ref: InstrumentRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    role: InstrumentMembershipRole = InstrumentMembershipRole.VIEWER,
):
    '''
    Add a person to the instrument at `role` (viewer, editor or admin). Every member reads the instrument's datasets.
    Requires admin on the instrument, granting at most your own role. The owner changes only through
    POST /resources/{mfid}/transfer_ownership. Service accounts are bound instead of added.
    '''
    target = Role.from_db(role.value)
    with Session(get_engine()) as session:
        instrument_mfid = get_instrument_or_404(session, instrument_ref).unique_id
        require_permission(session, auth_res, instrument_mfid, Permission.MANAGE_ACL)
        assert_not_pending_deletion(session, instrument_mfid)
        user = _member_user(session, user_ref)
        group = require_members_group(session, instrument_mfid)
        link = member_link(session, group, user)
        if link is not None:
            current = Role.from_db(link.role)
            if current == target:
                return load_members(session, auth_res, instrument_mfid)
            raise HTTPException(
                status_code=409,
                detail=(f"User '{user.unique_id}' is already a member of this instrument with role '{current.db_value}'. "
                        f"Use PATCH /instruments/{instrument_mfid}/users/{user.unique_id}?role={target.db_value} to change it."))
        require_grant(session, auth_res, instrument_mfid, target, current=None)
        session.add(UserAccessGroupLink(user_id=user.id, accessgroup_id=group.id, role=target.db_value))
        touch_resource_modification_time(session, instrument_mfid)
        session.commit()
        return load_members(session, auth_res, instrument_mfid)


@router.patch("/instruments/{instrument_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def set_instrument_user_role(
    instrument_ref: InstrumentRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    role: InstrumentMembershipRole,
):
    '''
    Change a member's role. Requires admin on the instrument; both the new and the current role must be at most
    your own. The owner's role changes only through POST /resources/{mfid}/transfer_ownership.
    '''
    target = Role.from_db(role.value)
    with Session(get_engine()) as session:
        instrument_mfid = get_instrument_or_404(session, instrument_ref).unique_id
        require_permission(session, auth_res, instrument_mfid, Permission.MANAGE_ACL)
        user = _member_user(session, user_ref)
        link = member_link(session, require_members_group(session, instrument_mfid), user)
        if link is None:
            raise HTTPException(status_code=404, detail=f"{user.unique_id} is not a member of this instrument")
        current = Role.from_db(link.role)
        if current is Role.OWNER:
            raise HTTPException(status_code=409, detail="Cannot change the owner's role this way; use POST /resources/{mfid}/transfer_ownership")
        require_grant(session, auth_res, instrument_mfid, target, current=current)
        link.role = target.db_value
        session.add(link)
        touch_resource_modification_time(session, instrument_mfid)
        session.commit()
        return load_members(session, auth_res, instrument_mfid)


@router.delete("/instruments/{instrument_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def remove_instrument_user(
    instrument_ref: InstrumentRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
):
    '''
    Remove a member. Members may leave on their own; otherwise this requires admin on the instrument and a member
    whose role is at most your own. The owner cannot be removed; transfer ownership first.
    '''
    with Session(get_engine()) as session:
        instrument_mfid = get_instrument_or_404(session, instrument_ref).unique_id
        user = resolve_user_by_identifier(session, user_ref)
        is_self = auth_res.is_user(user)
        if not is_self:
            require_permission(session, auth_res, instrument_mfid, Permission.MANAGE_ACL)
        link = member_link(session, require_members_group(session, instrument_mfid), user)
        if link is None:
            raise HTTPException(status_code=404, detail=f"{user.unique_id} is not a member of this instrument")
        current = Role.from_db(link.role)
        if current is Role.OWNER:
            raise HTTPException(status_code=409, detail="The instrument owner cannot be removed; use POST /resources/{mfid}/transfer_ownership first")
        if not is_self:
            require_grant(session, auth_res, instrument_mfid, current, current=current)
        session.delete(link)
        touch_resource_modification_time(session, instrument_mfid)
        session.commit()
        return load_members(session, auth_res, instrument_mfid)


@router.get("/instruments/{instrument_ref}/settings", response_model=ResourceSettingsRead, responses={200: {"headers": {"ETag": {"description": "Current settings revision; send it as `If-Match` on PATCH", "schema": {"type": "string"}}}}})
def read_instrument_settings(instrument_ref: InstrumentRef, auth_res: Annotated[Principal, Depends(authorize_user)], response: Response):
    '''The instrument's settings: `default_store_id`, the store uploads to its datasets use when neither the upload nor the dataset's project names one. Readable by members and callers whose platform role reads every record.'''
    with Session(get_engine()) as session:
        mfid = get_instrument_or_404(session, instrument_ref).unique_id
        if not may_view_members(auth_res, fetch_acl_rows(session, mfid)):
            raise HTTPException(status_code=403, detail="Access denied")
        return settings_response(session.get(ResourceSettings, mfid), response)


@router.patch("/instruments/{instrument_ref}/settings", response_model=ResourceSettingsRead, responses={200: {"headers": {"ETag": {"description": "Current settings revision; send it as `If-Match` on PATCH", "schema": {"type": "string"}}}}, 412: {"description": "If-Match does not match the current revision: `{\"detail\": {\"code\": \"etag_mismatch\", \"etag\": ..., \"message\": ...}}`"}, 422: {"description": "The patch is not an object, or the merged document has an unknown key, an unknown store (`unknown_store`), an invalid value, or exceeds 16 KiB"}})
def update_instrument_settings(instrument_ref: InstrumentRef, auth_res: Annotated[Principal, Depends(authorize_user)], response: Response, patch: Annotated[Any, Body()], if_match: Annotated[Optional[str], Header()] = None):
    '''Merge a JSON Merge Patch (RFC 7396) into the instrument's settings; `null` removes a key. Requires admin on the instrument. Send `If-Match` with the ETag from GET to refuse the change when another write happened first.'''
    with Session(get_engine()) as session:
        mfid = get_instrument_or_404(session, instrument_ref).unique_id
        require_permission(session, auth_res, mfid, Permission.MANAGE_ACL)
    return settings_response(update_settings(get_engine(), mfid, InstrumentSettings, patch, if_match), response)
