from fastapi import HTTPException
from sqlalchemy import Text, case, delete, exists, func, literal, union_all
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlmodel import Session, select

from app.models.access import AccessGrantRead, EntryCapabilities
from app.tables import RESOURCE_ROLE, AccessGroup, Dataset, Instrument, Project, Resource, ResourceACL, Sample, User
from app.auth.permissions import (
    PUBLIC_GROUP_NAME, PUBLIC_GROUP_NAMES, PUBLIC_PROJECT_GROUP_NAME, AccessGroupType, Principal, Role, access_role, record_role)


def access_grant_reads(session, grants) -> list[AccessGrantRead]:
    """AccessGrantRead for each (access_group, permission) pair, resolving the principals in three queries at most."""
    from app.services.instrument_members import instrument_of_members_group

    names = {kind: {ag.group_name for ag, _ in grants if ag.group_type == kind.value}
             for kind in (AccessGroupType.IDENTITY, AccessGroupType.PROJECT, AccessGroupType.INSTRUMENT)}
    names[AccessGroupType.INSTRUMENT] |= {instrument_of_members_group(ag.group_name) for ag, _ in grants
                                          if ag.group_type == AccessGroupType.INSTRUMENT_MEMBER.value}
    users = {u.unique_id: u for u in session.exec(select(User).where(User.unique_id.in_(names[AccessGroupType.IDENTITY])))} if names[AccessGroupType.IDENTITY] else {}
    projects = {p.unique_id: p for p in session.exec(select(Project).where(Project.unique_id.in_(names[AccessGroupType.PROJECT])))} if names[AccessGroupType.PROJECT] else {}
    instruments = {i.unique_id: i for i in session.exec(select(Instrument).where(Instrument.unique_id.in_(names[AccessGroupType.INSTRUMENT])))} if names[AccessGroupType.INSTRUMENT] else {}
    return [_grant_read(ag, permission, users, projects, instruments) for ag, permission in grants]


def access_grant_read(session, access_group: AccessGroup, permission: str) -> AccessGrantRead:
    return access_grant_reads(session, [(access_group, permission)])[0]


def _grant_read(access_group: AccessGroup, permission: str, users, projects, instruments) -> AccessGrantRead:
    group_name = access_group.group_name
    group_type = access_group.group_type
    if group_type == AccessGroupType.SYSTEM.value and group_name in PUBLIC_GROUP_NAMES:
        return AccessGrantRead(
            principal_id=group_name,
            principal_type="public",
            permission=permission,
            display_name="All authenticated users" + (", through the project" if group_name == PUBLIC_PROJECT_GROUP_NAME else ""),
        )
    if group_type == AccessGroupType.SYSTEM.value:
        return AccessGrantRead(
            principal_id=group_name,
            principal_type="system",
            permission=permission,
            display_name=group_name,
        )
    user = users.get(group_name) if group_type == AccessGroupType.IDENTITY.value else None
    if user:
        display_name = f"{user.first_name} {user.last_name}".strip() or None
        return AccessGrantRead(
            principal_id=user.unique_id,
            principal_type="service_account" if user.is_service_account else "user",
            permission=permission,
            kind="users",
            slug=user.username,
            display_name=display_name,
        )
    project = projects.get(group_name) if group_type == AccessGroupType.PROJECT.value else None
    if project:
        return AccessGrantRead(
            principal_id=project.unique_id,
            principal_type="project",
            permission=permission,
            kind="projects",
            slug=project.project_id,
            display_name=project.title or project.project_id,
        )
    if group_type == AccessGroupType.INSTRUMENT_MEMBER.value:
        from app.services.instrument_members import instrument_of_members_group

        instrument = instruments.get(instrument_of_members_group(group_name))
        if instrument:
            return AccessGrantRead(
                principal_id=instrument.unique_id,
                principal_type="instrument_members",
                permission=permission,
                slug=instrument.instrument_id,
                display_name=instrument.instrument_name,
            )
    instrument = instruments.get(group_name) if group_type == AccessGroupType.INSTRUMENT.value else None
    if instrument:
        return AccessGrantRead(
            principal_id=instrument.unique_id,
            principal_type="instrument",
            permission=permission,
            slug=instrument.instrument_id,
            display_name=instrument.instrument_name,
        )
    return AccessGrantRead(
        principal_id=group_name,
        principal_type="unknown",
        permission=permission,
    )


def with_grant_capabilities(session: Session, principal: Principal, mfid: str, grants: list[AccessGrantRead]) -> list[AccessGrantRead]:
    """Attach what the caller may do to each grant, by the rules of the /resources/{mfid}/access routes."""
    from app.auth.authorization import entry_capabilities, fetch_acl_rows

    resource_type = session.exec(select(Resource.resource_type).where(Resource.mfid == mfid)).first()
    owning_project = None
    if resource_type in ("dataset", "sample"):
        model = Dataset if resource_type == "dataset" else Sample
        owning_project = session.exec(select(model.project_mfid).where(model.unique_id == mfid)).first()
    actor = access_role(principal, fetch_acl_rows(session, mfid))
    for grant in grants:
        kind = grant.principal_type.value
        fixed = (
            (resource_type == "project" and kind != "public")
            or kind not in ("user", "service_account", "project", "public")
            or (kind == "project" and grant.principal_id == owning_project)
            or grant.principal_id == PUBLIC_PROJECT_GROUP_NAME
        )
        capabilities = entry_capabilities(actor, Role.from_db(grant.permission.value), fixed=fixed)
        if kind == "public":
            capabilities.update(can_change_role=False, assignable_roles=[])
        grant.capabilities = EntryCapabilities(**capabilities)
    return grants


def record_roles(session: Session, principal: Principal, mfids) -> dict[str, str]:
    """The caller's effective role on each record, ignoring public access, from one grant query."""
    from app.tables import ResourceACL

    mfids = list(dict.fromkeys(mfids))
    group_ids = {m.id for m in principal.groups}
    if not mfids or not group_ids:
        return {}
    rows_by_mfid: dict = {}
    for mfid, group_id, permission in session.exec(
        select(ResourceACL.mfid, ResourceACL.accessgroup_id, ResourceACL.permission)
        .where(ResourceACL.mfid.in_(mfids), ResourceACL.accessgroup_id.in_(group_ids))
    ).all():
        if permission is not None:
            rows_by_mfid.setdefault(mfid, []).append((group_id, Role.from_db(permission)))
    return {
        mfid: role.db_value
        for mfid, rows in rows_by_mfid.items()
        if (role := record_role(principal, rows)) is not None
    }


def sql_create_resource_acl(ag, mfid, session, permission):
    """Create an ACL entry. `permission` is the granted role."""
    if ag is None:
        raise ValueError(f"Access group not found: cannot create ACL for resource '{mfid}'")
    acl = session.exec(
        select(ResourceACL)
        .where(ResourceACL.accessgroup_id == ag.id)
        .where(ResourceACL.mfid == mfid)
    ).one_or_none()
    if not acl:
        acl = ResourceACL(accessgroup_id=ag.id, mfid=mfid, permission=permission.db_value)
        session.add(acl)
        session.flush()
    elif acl.permission is None:
        acl.permission = permission.db_value
        session.add(acl)
        session.flush()
    return acl


def create_standard_acls(session, mfid, owner_id, requestor_id, project_mfid=None):
    '''
    Create the standard set of ResourceACL entries for a newly created resource.
    - owner's ORCID group gets `owner`
    - project group gets `admin`, so project roles apply at face value
    - the `public_project` group gets `viewer` when the project is public
    Extra resource-specific ACLs (e.g. instrument group for datasets) should be added by the caller.

    No admin or read_only rows: platform admins bypass the ACL entirely and
    read_only is gone. Writing them would recreate the ~720k rows the migration
    just deleted.

    No requestor row either. The creator reaches the resource through the
    project group; a row per creator per resource expresses nothing.
    '''
    from app.auth.permissions import AccessGroupType, Role

    if owner_id:
        from app.services.users import identity_group_of

        owner = session.exec(select(User).where(User.unique_id == owner_id)).one_or_none()
        owner_ag = identity_group_of(session, owner.id) if owner is not None else None
        if owner_ag is None:
            raise HTTPException(
                status_code=409,
                detail=f"Owner '{owner_id}' has no personal access group",
            )
        sql_create_resource_acl(owner_ag, mfid, session=session, permission=Role.OWNER)

    if project_mfid:
        proj_ag = session.exec(select(AccessGroup).where(
            AccessGroup.group_name == project_mfid,
            AccessGroup.group_type == AccessGroupType.PROJECT.value,
        )).one_or_none()
        if proj_ag is None:
            raise HTTPException(
                status_code=409,
                detail=f"Project '{project_mfid}' has no access group",
            )
        sql_create_resource_acl(proj_ag, mfid, session=session, permission=Role.ADMIN)
        sync_public_project_grants(session, project_mfid, mfid)


def _system_group_id(session, name: str) -> int:
    group_id = session.exec(select(AccessGroup.id).where(
        AccessGroup.group_name == name, AccessGroup.group_type == AccessGroupType.SYSTEM.value)).one_or_none()
    if group_id is None:
        raise HTTPException(status_code=409, detail="Public access group is not provisioned")
    return group_id


def set_public(session, mfid: str, is_public: bool):
    """Add or remove the record's own grant for the virtual public group. The only writer of that
    grant, called when a record is created and by PUT and DELETE /resources/{mfid}/access/public."""
    group_id = _system_group_id(session, PUBLIC_GROUP_NAME)
    if is_public:
        session.exec(insert(ResourceACL).values(mfid=mfid, accessgroup_id=group_id, permission=Role.VIEWER.db_value).on_conflict_do_nothing())
    else:
        session.exec(delete(ResourceACL).where(ResourceACL.mfid == mfid, ResourceACL.accessgroup_id == group_id))


def sync_public_project_grants(session, project_mfid: str, mfid: str | None = None):
    """Make the `public_project` grants of a project's datasets and samples match whether the project
    is public; `mfid` limits it to one record. The only writer of those grants. The caller holds a lock
    on the project's resource row, so that no record enters or leaves the project meanwhile."""
    group_id = _system_group_id(session, PUBLIC_PROJECT_GROUP_NAME)
    records = union_all(*(select(model.unique_id).where(model.project_mfid == project_mfid) for model in (Dataset, Sample)))
    in_project = [Resource.mfid.in_(records)] + ([Resource.mfid == mfid] if mfid else [])
    if is_public(session, project_mfid):
        # Locked first, as the foreign key would: a record deleted meanwhile is then skipped instead of failing it.
        locked = select(Resource.mfid).where(*in_project).order_by(Resource.mfid).with_for_update(read=True, key_share=True).subquery()
        session.exec(
            insert(ResourceACL)
            .from_select(["mfid", "accessgroup_id", "permission"],
                         select(locked.c.mfid, literal(group_id), literal(Role.VIEWER.db_value, RESOURCE_ROLE)))
            .on_conflict_do_nothing()
        )
    else:
        session.exec(delete(ResourceACL).where(
            ResourceACL.accessgroup_id == group_id, ResourceACL.mfid.in_(select(Resource.mfid).where(*in_project))))


def _public_grants_of(mfid_column):
    return (ResourceACL.mfid == mfid_column, ResourceACL.accessgroup_id == AccessGroup.id,
            AccessGroup.group_name.in_(PUBLIC_GROUP_NAMES), AccessGroup.group_type == AccessGroupType.SYSTEM.value)


def public_grant_exists(mfid_column):
    """SQL expression for whether a record is public, on its own or through its project."""
    return exists().where(*_public_grants_of(mfid_column)).correlate_except(ResourceACL, AccessGroup)


def public_sources_column(mfid_column):
    """SQL expression for why a record is public: a list of `direct` and `project`, empty when private."""
    source = case((AccessGroup.group_name == PUBLIC_GROUP_NAME, "direct"), else_="project")
    return func.array(
        select(source).where(*_public_grants_of(mfid_column)).order_by(source)
        .correlate_except(ResourceACL, AccessGroup).scalar_subquery(),
        type_=ARRAY(Text),
    )


def public_sources_of(session, mfid: str) -> list[str]:
    return session.exec(select(public_sources_column(literal(mfid)))).one()


def public_fields(sources: list[str]) -> dict:
    """The `public` and `public_sources` response fields."""
    return {"public": bool(sources), "public_sources": sources}


def is_public(session, mfid: str) -> bool:
    return bool(public_sources_of(session, mfid))


def visibility_filter_for(resource_model, visibility: str):
    """
    Returns a SQLAlchemy filter narrowing to public or private resources.
    `visibility` is 'public' or 'private'; callers skip this entirely for 'all'.

    Public means on its own or through its project.
    """
    is_public = public_grant_exists(resource_model.unique_id)
    return is_public if visibility == "public" else ~is_public
