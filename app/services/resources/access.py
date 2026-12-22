from fastapi import HTTPException
from sqlmodel import Session, select

from app.models.access import AccessGrantRead, EntryCapabilities
from app.tables import AccessGroup, Dataset, Instrument, Project, Resource, ResourceACL, Sample, User
from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType, Permission, Principal, Role, effective_role, has_global_permission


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
    if group_type == AccessGroupType.SYSTEM.value and group_name == PUBLIC_GROUP_NAME:
        return AccessGrantRead(
            principal_id=PUBLIC_GROUP_NAME,
            principal_type="public",
            permission=permission,
            display_name="All authenticated users",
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
    actor = effective_role(principal, fetch_acl_rows(session, mfid))
    for grant in grants:
        kind = grant.principal_type.value
        fixed = (
            resource_type == "project"
            or kind not in ("user", "service_account", "project", "public")
            or (kind == "project" and grant.principal_id == owning_project)
        )
        capabilities = entry_capabilities(principal, actor, Role.from_db(grant.permission.value), floor=Role.ADMIN, fixed=fixed)
        if kind == "public":
            capabilities.update(can_change_role=False, assignable_roles=[])
        grant.capabilities = EntryCapabilities(**capabilities)
    return grants


def record_role(principal: Principal, acl_rows) -> Role | None:
    """The principal's effective role on a resource record, ignoring public
    access, which is visibility rather than a role."""
    public_ids = {m.id for m in principal.groups if m.group_name == PUBLIC_GROUP_NAME}
    return effective_role(principal, [(gid, role) for gid, role in acl_rows if gid not in public_ids])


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


def may_view_members(session: Session, principal: Principal, mfid: str) -> bool:
    """Platform administrators and callers holding any role on the resource
    other than through public access."""
    if has_global_permission(principal, Permission.MANAGE_ACL):
        return True
    from app.auth.authorization import fetch_acl_rows
    return record_role(principal, fetch_acl_rows(session, mfid)) is not None


def sql_create_resource_acl(ag, mfid, read, write, session, permission):
    """Create an ACL entry. `permission` is the granted role; read/write are
    the pre-role columns, kept in step until they are dropped in phase 5."""
    if ag is None:
        raise ValueError(f"Access group not found: cannot create ACL for resource '{mfid}'")
    acl = session.exec(
        select(ResourceACL)
        .where(ResourceACL.accessgroup_id == ag.id)
        .where(ResourceACL.mfid == mfid)
    ).one_or_none()
    if not acl:
        acl = ResourceACL(accessgroup_id=ag.id, mfid=mfid, read=read, write=write,
                          permission=permission.db_value)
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
        sql_create_resource_acl(owner_ag, mfid, read=True, write=True,
                                session=session, permission=Role.OWNER)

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
        sql_create_resource_acl(proj_ag, mfid, read=True, write=True,
                                session=session, permission=Role.ADMIN)


def set_public(session, mfid: str, is_public: bool):
    """Add or remove the resource's ACL entry against the virtual public group, which is what
    "public" means. The only writer of public state, called when a record is created and by
    PUT and DELETE /resources/{mfid}/access/public."""
    from sqlalchemy import update
    from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType, Role

    pub = session.exec(
        select(AccessGroup).where(
            AccessGroup.group_name == PUBLIC_GROUP_NAME,
            AccessGroup.group_type == AccessGroupType.SYSTEM.value,
        )
    ).one_or_none()
    if pub is None:
        if is_public:
            raise HTTPException(
                status_code=409,
                detail="Public access group is not provisioned",
            )
    # Older pods read these columns during a rollout, and Dataset.public overwrites the grant there.
    session.exec(update(Resource).where(Resource.mfid == mfid).values(public=is_public))
    session.exec(update(Dataset).where(Dataset.unique_id == mfid).values(public=is_public))
    if pub is None:
        return

    existing = session.exec(
        select(ResourceACL)
        .where(ResourceACL.mfid == mfid)
        .where(ResourceACL.accessgroup_id == pub.id)
    ).one_or_none()

    if is_public:
        if existing is None:
            existing = ResourceACL(
                mfid=mfid,
                accessgroup_id=pub.id,
                read=True,
                write=False,
                permission=Role.VIEWER.db_value,
            )
        else:
            existing.read = True
            existing.write = False
            existing.permission = Role.VIEWER.db_value
        session.add(existing)
    elif not is_public and existing is not None:
        session.delete(existing)


def public_grant_exists(mfid_column):
    """SQL expression for whether a record is public: an ACL entry for the virtual public group.
    Every response and filter reads this, never a `public` column."""
    from sqlalchemy import exists
    from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType

    return exists().where(
        ResourceACL.mfid == mfid_column,
        ResourceACL.accessgroup_id == (
            select(AccessGroup.id).where(
                AccessGroup.group_name == PUBLIC_GROUP_NAME,
                AccessGroup.group_type == AccessGroupType.SYSTEM.value,
            ).scalar_subquery()
        ),
    )


def is_public(session, mfid: str) -> bool:
    from sqlalchemy import literal
    return bool(session.exec(select(public_grant_exists(literal(mfid)))).one())


def visibility_filter_for(resource_model, visibility: str):
    """
    Returns a SQLAlchemy filter narrowing to public or private resources.
    `visibility` is 'public' or 'private'; callers skip this entirely for 'all'.

    Public means an ACL entry exists for the virtual public group.
    """
    is_public = public_grant_exists(resource_model.unique_id)
    return is_public if visibility == "public" else ~is_public
