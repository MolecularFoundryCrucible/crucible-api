from sqlmodel import Session, select

from app.models.access import AccessGrantRead, EntryCapabilities
from app.tables import AccessGroup, Dataset, Instrument, Project, Resource, Sample, User
from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType, Principal, Role, effective_role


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
            slug=user.username,
            display_name=display_name,
        )
    project = projects.get(group_name) if group_type == AccessGroupType.PROJECT.value else None
    if project:
        return AccessGrantRead(
            principal_id=project.unique_id,
            principal_type="project",
            permission=permission,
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
    if principal.is_platform_admin:
        return True
    from app.auth.authorization import fetch_acl_rows
    return record_role(principal, fetch_acl_rows(session, mfid)) is not None
