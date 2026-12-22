from typing import Annotated, Any, List, Optional

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import false, func, or_
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.api.path_params import ProjectRef, UserRef
from app.tables import (
    AccessGroup, Project, Resource, ResourceSettings, ScientificMetadataBinary, User, UserAccessGroupLink,
)
from app.models.resource_settings import ProjectSettings, ResourceSettingsRead
from app.services.resources.capabilities import record_capabilities
from app.services.resources.settings import settings_response, update_settings
from app.services.resources.pagination import (
    ResourcePaginationSpec, execute_resource_page, person_sort, prepare_resource_pagination)
from app.auth.authentication import authorize_user, load_principal
from app.auth.authorization import caller_row, access_selector_filter, fetch_acl_rows, is_platform_admin, permission_filter, project_member_filter, project_owner_affiliation_filter, require_grant, require_permission, require_platform_permission, resolve_access_principal
from app.auth.permissions import (
    AccessGroupType, Permission, PlatformPermission, Principal, Role, has_global_permission, has_project_permission,
    may_view_members)
from app.utils.search_utils import NAME_SEARCHES, name_search
from app.services.resources.rows import record_resource, touch_resource_modification_time
from app.services.resources.pending_deletion import deletion_filter_for
from app.services.resources.access import sql_create_resource_acl
from app.services.resources.pending_deletion import assert_not_pending_deletion
from app.services.users import person_by_reference, resolve_user, resolve_user_by_identifier, sql_add_user_to_access_group
from app.services.resources.projects import (
    project_fields, project_leads,
    assert_project_id_available, project_id_is_reserved, project_id_matches, sql_add_user_to_project,
    resolve_project_reference)
from app.models.access_groups import AccessGroupMemberRead
from app.models.pagination import PaginatedResponse
from app.models.facets import FacetResponse
from app.models.query_params import (
    ProjectDetailQuery, ProjectFacetField, ProjectFacetQuery, ProjectFilterQuery, ProjectListQuery, ProjectSearchQuery,
)
from app.services.resources.facets import list_project_facets
from app.services.resources.filters import field_filter, resource_time_predicates
from app.models.projects import (
    ProjectCreate, ProjectMembershipRole, ProjectRead, ProjectUpdate, ProjectWithLead)
from app.models.users import UserPublicRead
from app.services.resources.details import (
    ResourceDetailOptions,
    load_project_detail,
    load_project_members,
    with_member_capabilities,
)

router = APIRouter(tags=["projects"])
RESERVED_PROJECT_ID = {"code": "project_id_reserved", "message": "This project_id is reserved; only an administrator can create or rename a project with it"}



def _owned_by_any(session, refs):
    """Projects whose owner is any of the people named by `refs`; unknown people match nothing."""
    owners = [person.unique_id for ref in refs if (person := person_by_reference(session, ref)) is not None]
    return or_(*(project_member_filter(owner, Project, roles=(Role.OWNER,)) for owner in owners)) if owners else false()


def _led_by_any(session, refs):
    leads = [person.id for ref in refs if (person := person_by_reference(session, ref)) is not None]
    return Project.lead_user_id.in_(leads) if leads else false()


def _project_predicates(session, principal, params: ProjectFilterQuery, exclude: ProjectFacetField | None = None) -> list:
    """The GET /projects filters, without the one on exclude, for that field's facet."""
    if params.accessible_to_user or params.accessible_to_project:
        predicates = [access_selector_filter(
            session,
            principal,
            Project,
            user_refs=params.accessible_to_user,
            project_refs=params.accessible_to_project,
        )]
    elif params.project_id is not None or params.mfid is not None or has_global_permission(principal, Permission.READ):
        predicates = []
    else:
        predicates = [project_member_filter(principal.user_id, Project)]
    if params.project_id is not None:
        predicates.append(project_id_matches(params.project_id))
    if params.mfid is not None:
        predicates.append(Project.unique_id.in_(params.mfid))
    if params.member_ref:
        roles = [Role.from_db(r.value) for r in params.member_role or ()] or None
        for member_id in _resolve_member_selectors(session, principal, params.member_ref):
            predicates.append(project_member_filter(member_id, Project, roles=roles))
    if params.affiliation:
        predicates.append(project_owner_affiliation_filter(principal, Project))
    if params.owner_ref:
        predicates.append(_owned_by_any(session, params.owner_ref))
    if exclude is not ProjectFacetField.LEAD:
        lead = _led_by_any(session, params.lead_ref) if params.lead_ref else None
        if (predicate := field_filter(lead, Project.lead_user_id, params.lead_is_null)) is not None:
            predicates.append(predicate)
    if exclude is not ProjectFacetField.ROLE:
        role = project_member_filter(principal.user_id, Project, roles=[Role.from_db(r.value) for r in params.role]) if params.role else None
        if params.role_is_null is None:
            predicate = role
        else:
            member = project_member_filter(principal.user_id, Project)
            if params.role_is_null:
                predicate = ~member if role is None else or_(role, ~member)
            else:
                predicate = member if role is None else role
        if predicate is not None:
            predicates.append(predicate)
    predicates.append(deletion_filter_for(Project))
    if params.active_since is not None:
        predicates.append(Project.last_activity_at >= params.active_since)
    predicates += resource_time_predicates(params, Project.unique_id)
    return predicates


def _validate_service_account_project_role(user: User, role: Role) -> None:
    if (
        user.is_service_account
        and not is_platform_admin(user)
        and role > Role.CONTRIBUTOR
    ):
        raise HTTPException(
            status_code=422,
            detail="Non-admin service accounts cannot hold a project role above contributor",
        )


def _project_capabilities(session, principal, project):
    return record_capabilities(session, principal, "project", project.unique_id)


@router.post("/projects", response_model=ProjectRead)
def create_project(auth_res: Annotated[Principal, Depends(authorize_user)], P: ProjectCreate):
    """
    Create a new project. Name the project lead with owner_ref. The lead must be an
    existing person, not a service account. Only an administrator may name
    someone else as the lead (403 otherwise), and only a project an administrator
    creates has `proposal_sync` on.
    Returns 409 if a project with the given project_id already exists.
    """
    require_platform_permission(auth_res, PlatformPermission.CREATE_PROJECT)
    named_lead_fields = [P.project_lead, P.project_lead_orcid, P.project_lead_email, P.project_lead_username]
    if not any(named_lead_fields):
        raise HTTPException(status_code=400, detail="owner_ref must be provided.")
    if P.project_lead and any(named_lead_fields[1:]):
        raise HTTPException(status_code=400, detail="Provide project_lead or one of project_lead_orcid/_email/_username, not both.")

    with Session(get_engine()) as session:
        existing = session.exec(select(Project).where(project_id_matches(P.project_id))).one_or_none()
        if existing is not None:
            raise HTTPException(status_code=409, detail=f"Project '{P.project_id}' already exists. Use PATCH to update it.")

        if not auth_res.may(PlatformPermission.USE_RESERVED_NAME) and project_id_is_reserved(P.project_id):
            raise HTTPException(status_code=403, detail=RESERVED_PROJECT_ID)

        # The project does not exist, so any access group already holding this
        # name belongs to something else. add_or_update below would reuse it.
        assert_project_id_available(session, P.project_id)

        if P.project_lead:
            project_lead = resolve_user_by_identifier(session, P.project_lead)
        else:
            project_lead = resolve_user(session, orcid=P.project_lead_orcid, email=P.project_lead_email, username=P.project_lead_username)
        if project_lead.is_service_account:
            raise HTTPException(status_code=422, detail="A service account cannot lead a project")
        if not auth_res.may(PlatformPermission.CREATE_PROJECT_FOR_OTHERS) and not auth_res.is_user(project_lead):
            raise HTTPException(status_code=403, detail={"code": "lead_must_be_caller", "message": "Only an administrator can create a project led by someone else"})

        prop = Project(
            project_id=P.project_id,
            organization=P.organization,
            status=P.status,
            title=P.title,
            lead_user_id=project_lead.id,
            project_lead_email=project_lead.email,
            proposal_sync=auth_res.may(PlatformPermission.UPDATE_PROPOSAL_SYNC),
        )
        session.add(prop)

        # ag.users.append would insert a link row with no role, failing closed to viewer.
        # Group is keyed by the project's MFID (unique_id), not project_id, see
        # docs/permissions.md, "Groups".
        ag = sql_add_user_to_access_group(project_lead.unique_id, prop.unique_id,
                                          session, role=Role.OWNER,
                                          group_type=AccessGroupType.PROJECT)

        record_resource(session, prop.unique_id, "project")
        sql_create_resource_acl(ag, prop.unique_id, read=True, write=True,
                                session=session, permission=Role.OWNER)

        session.commit()
        session.refresh(prop)
        capability_principal = (
            auth_res if has_global_permission(auth_res, Permission.TRANSFER)
            else load_principal(session, auth_res.internal_user_id)
        )
        return ProjectRead(
            **project_fields(prop, project_lead),
            capabilities=_project_capabilities(session, capability_principal, prop),
        )


PROJECT_PAGINATION = ResourcePaginationSpec(
    kind="project",
    unique_id_column=Project.unique_id,
    sorts={
        "project_id": Project.project_id,
        "title": func.lower(Project.title),
        "created": Resource.creation_time,
        "updated": func.coalesce(Resource.modification_time, Resource.creation_time),
        "activity": Project.last_activity_at,
        "lead": person_sort(Project.lead_user_id),
        "role": lambda user_id: (
            select(UserAccessGroupLink.role)
            .join(AccessGroup, AccessGroup.id == UserAccessGroupLink.accessgroup_id)
            .join(User, User.id == UserAccessGroupLink.user_id)
            .where(AccessGroup.group_name == Project.unique_id, AccessGroup.group_type == AccessGroupType.PROJECT.value, User.unique_id == user_id)
            .correlate(Project)
            .scalar_subquery()
        ),
    },
    default_sort="project_id",
    default_direction="asc",
)


@router.get("/projects", response_model=PaginatedResponse[ProjectWithLead])
def list_projects(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[ProjectListQuery, Query()],
    request: Request = None,
):
    '''
    Returns a paginated list of projects the user is authorized to see, including the resolved project lead
    and the caller's own membership role.
    Pass affiliation=owner to return only projects authoritatively owned by the caller.
    Pass member_ref (and optionally member_role) to return only projects where the given users are members.
    Pass lead_ref to filter by project lead, and role to keep only projects where the caller holds one of those roles.
    Pass sort=project_id|title|created|updated|activity|lead|role with direction=asc|desc to change the order,
    and active_since to keep only projects with recent activity.
    Pass include_total=false to omit the exact authorization-filtered count.
    Exact project_id and mfid lookups find any project, like GET /projects/{project_ref}.
    '''
    project_id = params.project_id
    include_metadata = params.include_metadata
    include_members = params.include_members
    include_total = params.include_total
    pagination = prepare_resource_pagination(
        params=params,
        query_params=request.query_params if request is not None else {},
        spec=PROJECT_PAGINATION,
        result_filters=params.normalized_result_filters(),
        user_id=auth_res.user_id,
    )

    with Session(get_engine()) as session:
        base = (
            select(Project, Resource)
            .join(Resource, Resource.mfid == Project.unique_id, isouter=True)
            .where(*_project_predicates(session, auth_res, params))
        )

        total = (
            session.exec(select(func.count()).select_from(base.with_only_columns(Project.id).subquery())).one()
            if include_total is not False
            else None
        )
        page = execute_resource_page(session, base, pagination)
        rows = [(row[0], row[1]) for row in page.rows]
        props = [proj for proj, _ in rows]
        metadata_by_mfid = {}
        if include_metadata and props:
            metadata_by_mfid = {
                smb.unique_id: smb.scientific_metadata
                for smb in session.exec(
                    select(ScientificMetadataBinary)
                    .where(ScientificMetadataBinary.unique_id.in_([p.unique_id for p in props]))
                    .where(permission_filter(auth_res, ScientificMetadataBinary, Permission.READ))
                ).all()
            }

        leads = project_leads(session, props)

        items = []
        for proj, resource in rows:
            caller_role = auth_res.role_in(proj.unique_id)
            may_see_members = has_project_permission(auth_res, proj.unique_id, Permission.READ)
            lead_user = leads.get(proj.lead_user_id)
            lead = UserPublicRead.model_validate(lead_user) if lead_user else None
            members = _get_project_users(proj, session, auth_res) if include_members and may_see_members else None
            items.append(ProjectWithLead(
                **project_fields(proj, lead_user),
                lead=lead,
                creation_time=resource.creation_time if resource else None,
                modification_time=resource.modification_time if resource else None,
                scientific_metadata=metadata_by_mfid.get(proj.unique_id),
                members=members,
                capabilities=_project_capabilities(session, auth_res, proj) if project_id is not None else None,
                role=caller_role.db_value if caller_role is not None else None,
            ))
        return PaginatedResponse(
            total=total,
            limit=params.limit,
            offset=params.offset if params.cursor is None else None,
            items=items,
            next_cursor=page.next_cursor,
        )


def _resolve_member_selectors(session, caller: Principal, user_refs) -> list[str]:
    """Canonical user IDs for the member_ref filter, with the same targeting rule
    as accessible_to_user: self, or anyone for platform contributors and admins."""
    resolved = []
    for user_ref in dict.fromkeys(user_refs):
        user_id = resolve_access_principal(session, caller, user_ref, allow_global_contributor=True).user_id
        if user_id not in resolved:
            resolved.append(user_id)
    return resolved


@router.get("/projects/facets", response_model=FacetResponse)
def get_project_facets(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[ProjectFacetQuery, Query()],
):
    '''
    Counts the projects GET /projects would list for each project lead (field=lead) or for each of the caller's roles
    (field=role; null where the caller is not a member).
    Each field is counted under every filter except its own, so a facet lists the values its filter can switch to.
    '''
    with Session(get_engine()) as session:
        return list_project_facets(session, auth_res, params, _project_predicates(session, auth_res, params, exclude=params.field))


@router.get("/projects/search", response_model=PaginatedResponse[ProjectWithLead])
def search_projects(
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[ProjectSearchQuery, Query()],
):
    '''
    Search projects by title or project_id across all projects, not just ones the
    caller is a member of. This is how a user discovers a project to request to
    join via POST /projects/{project_ref}/join_requests. Returns results ordered by
    match quality. Maximum 50 results. Items have the GET /projects shape without
    scientific metadata and members, which stay member-only.
    '''
    with Session(get_engine()) as session:
        query = select(Project).where(deletion_filter_for(Project))
        if params.affiliation:
            query = query.where(project_owner_affiliation_filter(auth_res, Project))
        if params.owner_ref:
            query = query.where(_owned_by_any(session, params.owner_ref))
        results = session.exec(name_search(session, query, NAME_SEARCHES["project"], params.q, params.limit)).all()
        leads = project_leads(session, results)
        items = []
        for project in results:
            lead = leads.get(project.lead_user_id)
            role = auth_res.role_in(project.unique_id)
            items.append(ProjectWithLead(
                **project_fields(project, lead),
                lead=UserPublicRead.model_validate(lead) if lead else None,
                role=role.db_value if role is not None else None,
            ))
        return PaginatedResponse(limit=params.limit, items=items)


@router.get("/projects/{project_ref}", response_model=ProjectWithLead)
def read_project(
    project_ref: ProjectRef,
    response: Response,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    params: Annotated[ProjectDetailQuery, Query()],
):
    '''
    Returns the project object for the provided MFID. Project slugs remain
    accepted temporarily for compatibility.
    Any authenticated user can read basic project info (project_id, organization,
    status, title) to support discovery for join requests. scientific_metadata is
    returned to callers who can read the project, and members only to its members and
    callers whose platform role reads every record; public access does not count.
    The lead and member profiles are always public-safe and never include email.
    '''
    with Session(get_engine()) as session:
        prop = resolve_project_reference(project_ref, session)
        if prop is None:
            raise HTTPException(status_code=404, detail="Project not found")

        if prop.project_id.casefold() == project_ref.casefold():
            response.headers["Content-Location"] = f"/projects/{prop.unique_id}"

        return load_project_detail(
            session,
            auth_res,
            prop.unique_id,
            project=prop,
            options=ResourceDetailOptions(
                include_metadata=params.include_metadata,
                include_members=params.include_members,
            ),
        )


@router.patch("/projects/{project_ref}", response_model=ProjectWithLead)
def update_project(project_ref: ProjectRef, auth_res: Annotated[Principal, Depends(authorize_user)], project_update: ProjectUpdate):
    '''
    Partially update a project record. Only fields provided in the request body are modified.
    Accessible by admins and the project lead.
    Leadership is not a field here — ProjectUpdate has no project_lead_*
    fields (extra="forbid" 422s if you send one). Use
    POST /resources/{proj_id}/transfer_ownership instead.

    project_id may be changed (renamed) here. Datasets, samples, and memberships
    link to the project by MFID, so a rename changes only the project row.
    Only an administrator may set `proposal_sync` (403 otherwise); a rename by
    anyone else turns it off.
    '''
    with Session(get_engine()) as session:
        project = resolve_project_reference(project_ref, session)

        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")

        require_permission(session, auth_res, project.unique_id, Permission.EDIT)

        update_data = project_update.model_dump(exclude_unset=True)
        if "proposal_sync" in update_data and not auth_res.may(PlatformPermission.UPDATE_PROPOSAL_SYNC):
            raise HTTPException(status_code=403, detail="Only an administrator can change proposal_sync")

        if update_data.get("project_id") and update_data["project_id"] != project.project_id:
            if not auth_res.may(PlatformPermission.USE_RESERVED_NAME):
                if project_id_is_reserved(update_data["project_id"]) or project_id_is_reserved(project.project_id):
                    raise HTTPException(status_code=403, detail=RESERVED_PROJECT_ID)
                update_data["proposal_sync"] = False
            existing = session.exec(
                select(Project).where(
                    project_id_matches(update_data["project_id"]),
                    Project.id != project.id,
                )
            ).one_or_none()
            if existing is not None:
                raise HTTPException(status_code=409, detail=f"Project '{update_data['project_id']}' already exists.")
            assert_project_id_available(session, update_data["project_id"])

        for key, value in update_data.items():
            setattr(project, key, value)

        session.add(project)
        touch_resource_modification_time(session, project.unique_id)
        session.commit()
        session.refresh(project)
        lead = session.get(User, project.lead_user_id) if project.lead_user_id is not None else None
        resource = session.exec(select(Resource).where(Resource.mfid == project.unique_id)).one_or_none()
        return ProjectWithLead(
            **project_fields(project, lead),
            lead=lead,
            creation_time=resource.creation_time if resource else None,
            modification_time=resource.modification_time if resource else None,
            capabilities=_project_capabilities(session, auth_res, project),
        )


def _get_project_users(project: Project, session, principal: Principal) -> List[AccessGroupMemberRead]:
    '''Public-safe project members, their role, and what the caller may do to each.'''
    return with_member_capabilities(session, principal, project.unique_id, load_project_members(session, project.project_id))
@router.get("/projects/{project_ref}/users", response_model=PaginatedResponse[AccessGroupMemberRead])
def read_users_on_project(project_ref: ProjectRef, auth_res: Annotated[Principal, Depends(authorize_user)],
                          limit: int = Query(default=100, ge=1, le=1000),
                          offset: int = Query(default=0, ge=0)):
    '''
    Returns a paginated list of users associated with the project ID.
    Readable by members of the project and callers whose platform role reads every record; public access does not count.
    '''
    with Session(get_engine()) as session:
        project = resolve_project_reference(project_ref, session)
        if project is None:
            raise HTTPException(status_code=404, detail="Project not found")

        if not may_view_members(auth_res, fetch_acl_rows(session, project.unique_id)):
            raise HTTPException(status_code=403, detail="Access denied")

        all_users = _get_project_users(project, session, auth_res)
        return PaginatedResponse(total=len(all_users), limit=limit, offset=offset, items=all_users[offset:offset + limit])


def _resolve_member(session, user_ref: str, email: Optional[str], username: Optional[str]) -> User:
    if email or username:
        return resolve_user(session, email=email, username=username)
    return resolve_user_by_identifier(session, user_ref)


@router.post("/projects/{project_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def add_users_to_project(
    project_ref: ProjectRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    email: Annotated[Optional[str], Query(deprecated=True, description="Deprecated. Put the username in the path instead; email in URLs is discouraged.")] = None,
    username: Annotated[Optional[str], Query(deprecated=True, description="Deprecated. Put the username in the path instead.")] = None,
    role: ProjectMembershipRole = ProjectMembershipRole.CONTRIBUTOR,
):
    '''
    Add a user to a project at `role`, defaulting to contributor.

    Requires admin or above in the project, granting at most your own role.
    Cannot seat someone as owner this way; a project has exactly one owner,
    changed only via POST /resources/{mfid}/transfer_ownership.
    '''
    internal_role = Role.from_db(role.value)
    if internal_role == Role.OWNER:
        raise HTTPException(
            status_code=409,
            detail="Cannot appoint an owner this way; use POST /resources/{mfid}/transfer_ownership")

    with Session(get_engine()) as session:
        proj = resolve_project_reference(project_ref, session)
        if proj is None:
            raise HTTPException(status_code=404, detail=f'Project {project_ref} not found')

        require_permission(session, auth_res, proj.unique_id, Permission.MANAGE_ACL)
        assert_not_pending_deletion(session, proj.unique_id)
        user = _resolve_member(session, user_ref, email, username)
        _validate_service_account_project_role(user, internal_role)
        ag = session.exec(
            select(AccessGroup).where(AccessGroup.group_name == proj.unique_id)
        ).one_or_none()
        if ag is not None:
            existing_link = session.exec(
                select(UserAccessGroupLink)
                .where(UserAccessGroupLink.user_id == user.id)
                .where(UserAccessGroupLink.accessgroup_id == ag.id)
            ).one_or_none()
            if existing_link is not None and existing_link.role is not None:
                current_role = Role.from_db(existing_link.role)
                if current_role == internal_role:
                    return _get_project_users(proj, session, auth_res)
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"User '{user.unique_id}' is already a member of project "
                        f"'{proj.project_id}' with role '{current_role.db_value}'. "
                        f"Use PATCH /projects/{proj.unique_id}/users/{user.unique_id}"
                        f"?role={internal_role.db_value} to change it."
                    ),
                )

        require_grant(session, auth_res, proj.unique_id, internal_role, current=None)

        sql_add_user_to_project(user, proj.project_id, session, role=internal_role, actor=caller_row(session, auth_res))
        session.commit()

        return _get_project_users(proj, session, auth_res)


@router.patch("/projects/{project_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def set_project_user_role(
    project_ref: ProjectRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    role: ProjectMembershipRole,
):
    '''
    Change a member's role in a project.

    Requires admin or above in the project. The new role and the member's current
    role must be at most your own.

    Cannot grant or touch owner standing at all, even as the owner yourself.
    a project has exactly one owner, changed only via
    POST /resources/{mfid}/transfer_ownership.
    '''
    internal_role = Role.from_db(role.value)
    if internal_role == Role.OWNER:
        raise HTTPException(
            status_code=409,
            detail="Cannot appoint an owner this way; use POST /resources/{mfid}/transfer_ownership")

    with Session(get_engine()) as session:
        proj = resolve_project_reference(project_ref, session)
        if proj is None:
            raise HTTPException(status_code=404, detail=f'Project {project_ref} not found')

        require_permission(session, auth_res, proj.unique_id, Permission.MANAGE_ACL)

        user = resolve_user_by_identifier(session, user_ref)
        _validate_service_account_project_role(user, internal_role)
        ag = session.exec(select(AccessGroup).where(AccessGroup.group_name == proj.unique_id)).one_or_none()
        if ag is None:
            raise HTTPException(status_code=404, detail=f'Project {project_ref} not found')

        link = session.exec(
            select(UserAccessGroupLink)
            .where(UserAccessGroupLink.user_id == user.id)
            .where(UserAccessGroupLink.accessgroup_id == ag.id)
        ).one_or_none()
        if link is None:
            raise HTTPException(status_code=404,
                                detail=f'{user.unique_id} is not a member of {proj.project_id}')

        current = Role.from_db(link.role) if link.role else None
        if current is Role.OWNER:
            raise HTTPException(
                status_code=409,
                detail="Cannot change the owner's standing this way; use POST /resources/{mfid}/transfer_ownership")
        require_grant(session, auth_res, proj.unique_id, internal_role, current=current)

        link.role = internal_role.db_value
        session.add(link)
        touch_resource_modification_time(session, proj.unique_id)
        session.commit()

        return _get_project_users(proj, session, auth_res)


@router.delete("/projects/{project_ref}/users/{user_ref}", response_model=List[AccessGroupMemberRead])
def remove_user_from_project(
    project_ref: ProjectRef,
    user_ref: UserRef,
    auth_res: Annotated[Principal, Depends(authorize_user)],
    email: Annotated[Optional[str], Query(deprecated=True, description="Deprecated. Put the username in the path instead; email in URLs is discouraged.")] = None,
    username: Annotated[Optional[str], Query(deprecated=True, description="Deprecated. Put the username in the path instead.")] = None,
):
    '''
    Remove a user from a project. Members may leave on their own; otherwise this
    requires admin or above in the project and a member whose role is at most
    your own. The owner cannot be removed; transfer ownership first.
    '''
    with Session(get_engine()) as session:
        proj = resolve_project_reference(project_ref, session)
        if proj is None:
            raise HTTPException(status_code=404, detail=f"Project {project_ref} not found")
        user = _resolve_member(session, user_ref, email, username)
        is_self = auth_res.is_user(user)
        if not is_self:
            require_permission(session, auth_res, proj.unique_id, Permission.MANAGE_ACL)

        ag = session.exec(select(AccessGroup).where(AccessGroup.group_name == proj.unique_id)).one_or_none()
        ag_link = session.exec(
            select(UserAccessGroupLink).where(
                UserAccessGroupLink.user_id == user.id,
                UserAccessGroupLink.accessgroup_id == ag.id,
            )
        ).one_or_none() if ag else None
        if ag_link is None:
            raise HTTPException(status_code=404, detail=f"User {user.unique_id} is not a member of project {proj.project_id}")
        current = Role.from_db(ag_link.role)
        if current is Role.OWNER:
            raise HTTPException(status_code=409, detail="The project owner cannot be removed; use POST /resources/{mfid}/transfer_ownership first")
        if not is_self:
            require_grant(session, auth_res, proj.unique_id, current, current=current)
        session.delete(ag_link)

        touch_resource_modification_time(session, proj.unique_id)
        session.commit()
        return _get_project_users(proj, session, auth_res)


def _project_mfid(session, project_ref) -> str:
    proj = resolve_project_reference(project_ref, session)
    if proj is None:
        raise HTTPException(status_code=404, detail=f"Project {project_ref} not found")
    return proj.unique_id


@router.get("/projects/{project_ref}/settings", response_model=ResourceSettingsRead, responses={200: {"headers": {"ETag": {"description": "Current settings revision; send it as `If-Match` on PATCH", "schema": {"type": "string"}}}}})
def read_project_settings(project_ref: ProjectRef, auth_res: Annotated[Principal, Depends(authorize_user)], response: Response):
    '''The project's settings: `default_store_id`, the store uploads to its datasets use unless an upload names one. Readable by members and callers whose platform role reads every record.'''
    with Session(get_engine()) as session:
        mfid = _project_mfid(session, project_ref)
        if not may_view_members(auth_res, fetch_acl_rows(session, mfid)):
            raise HTTPException(status_code=403, detail="Access denied")
        return settings_response(session.get(ResourceSettings, mfid), response)


@router.patch("/projects/{project_ref}/settings", response_model=ResourceSettingsRead, responses={200: {"headers": {"ETag": {"description": "Current settings revision; send it as `If-Match` on PATCH", "schema": {"type": "string"}}}}, 412: {"description": "If-Match does not match the current revision: `{\"detail\": {\"code\": \"etag_mismatch\", \"etag\": ..., \"message\": ...}}`"}, 422: {"description": "The patch is not an object, or the merged document has an unknown key, an unknown store (`unknown_store`), an invalid value, or exceeds 16 KiB"}})
def update_project_settings(project_ref: ProjectRef, auth_res: Annotated[Principal, Depends(authorize_user)], response: Response, patch: Annotated[Any, Body()], if_match: Annotated[Optional[str], Header()] = None):
    '''Merge a JSON Merge Patch (RFC 7396) into the project's settings; `null` removes a key. Requires admin on the project. Send `If-Match` with the ETag from GET to refuse the change when another write happened first.'''
    with Session(get_engine()) as session:
        mfid = _project_mfid(session, project_ref)
        require_permission(session, auth_res, mfid, Permission.MANAGE_ACL)
    return settings_response(update_settings(get_engine(), mfid, ProjectSettings, patch, if_match), response)
