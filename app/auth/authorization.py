"""What a Principal may do: resource permissions, grants, the SQL filters that apply them, and safeguards."""
import datetime
from datetime import timedelta
from typing import Callable, Iterable, Optional, Sequence

from fastapi import HTTPException
from sqlalchemy.sql import and_
from sqlmodel import select

from app.auth.authentication import load_principal
from app.auth.permissions import (
    PUBLIC_GROUP_NAME, SESSION, THRESHOLDS, AccessGroupType, Permission, PlatformPermission, PlatformRole,
    Principal, Role, can_grant, effective_role, has_global_permission, has_permission)
from app.models.resource import ResourceCapabilities
from app.tables import User


def fetch_acl_rows(session, mfid: str):
    """(accessgroup_id, permission) for one resource."""
    from app.tables import ResourceACL
    rows = session.exec(
        select(ResourceACL.accessgroup_id, ResourceACL.permission)
        .where(ResourceACL.mfid == mfid)
    ).all()
    return [(gid, Role.from_db(r)) for gid, r in rows if r is not None]


def _has_resource_permission(principal: Principal, acl_rows, permission: Permission) -> bool:
    if has_global_permission(principal, permission):
        return True
    return has_permission(principal, acl_rows, permission)


def resource_capabilities(session, principal: Principal, mfid: str, *,
                          manage_access_floor: Role = THRESHOLDS[Permission.MANAGE_ACL],
                          allow_peer_grants: bool = True,
                          status_permission: Optional[Permission] = Permission.DELETE,
                          acl_rows: Optional[Sequence[tuple[int, Role]]] = None,
                          can_delete: bool | Callable[[], bool] = False,
                          request_deletion_with: Optional[Permission] = None,
                          deletion_requested: Optional[bool] = None,
                          holds_files: bool = False,
                          grant_roles: Sequence[Role] = (Role.ADMIN, Role.EDITOR, Role.CONTRIBUTOR, Role.VIEWER)) -> ResourceCapabilities:
    if acl_rows is None:
        acl_rows = fetch_acl_rows(session, mfid)
    actor_role = effective_role(principal, acl_rows)

    max_grant_role = None
    if has_global_permission(principal, Permission.MANAGE_ACL):
        max_grant_role = grant_roles[0].db_value
    elif not principal.is_service_account:
        for target in grant_roles:
            if can_grant(
                actor_role,
                target,
                floor=manage_access_floor,
                allow_peer=allow_peer_grants,
            ):
                max_grant_role = target.db_value
                break

    may_delete = (
        _has_resource_permission(principal, acl_rows, Permission.HARD_DELETE)
        and (can_delete() if callable(can_delete) else can_delete)
    )

    if request_deletion_with is None:
        may_request_deletion = may_delete
    else:
        may_request_deletion = _has_resource_permission(principal, acl_rows, request_deletion_with)
    may_delete_files = holds_files and _has_resource_permission(principal, acl_rows, Permission.DELETE)
    if may_request_deletion or may_delete_files:
        if deletion_requested is None:
            from app.services.resources.pending_deletion import get_active_deletion_request
            deletion_requested = get_active_deletion_request(session, mfid) is not None
        may_request_deletion = may_request_deletion and not deletion_requested
        may_delete_files = may_delete_files and not deletion_requested

    from app.services.resources.access import record_role

    return ResourceCapabilities(
        can_edit=_has_resource_permission(
            principal, acl_rows, Permission.EDIT),
        can_manage_access=max_grant_role is not None,
        can_view_access=has_global_permission(principal, Permission.MANAGE_ACL) or record_role(principal, acl_rows) is not None,
        can_change_status=(
            status_permission is not None
            and _has_resource_permission(
                principal, acl_rows, status_permission)
        ),
        can_transfer=_has_resource_permission(
            principal, acl_rows, Permission.TRANSFER),
        can_delete=may_delete,
        can_delete_files=may_delete_files,
        can_request_deletion=may_request_deletion,
        max_grant_role=max_grant_role,
    )


def require_permission(session, principal: Principal, mfid: str,
                       permission: Permission,
                       acl_rows: Optional[Sequence[tuple[int, Role]]] = None) -> Optional[Role]:
    """Raise 403 unless `principal` may perform `permission` on `mfid`.

    Returns the effective ACL role, so a caller needing to branch further does
    not recompute it. None means access came from a platform role rather than
    an ACL entry.

    """
    if acl_rows is None:
        acl_rows = fetch_acl_rows(session, mfid)
    if not _has_resource_permission(principal, acl_rows, permission):
        raise HTTPException(status_code=403, detail="Access denied")
    if has_global_permission(principal, Permission.TRANSFER):
        return None
    return effective_role(principal, acl_rows)


GRANTABLE_ROLES = (Role.VIEWER, Role.CONTRIBUTOR, Role.EDITOR, Role.ADMIN)


def entry_capabilities(principal: Principal, actor: Optional[Role], current: Optional[Role], *,
                       floor: Role, is_self: bool = False, fixed: bool = False,
                       roles: Sequence[Role] = GRANTABLE_ROLES) -> dict:
    """The capabilities object for one member or grant, decided by the same rule as require_grant."""

    if fixed or current is Role.OWNER:
        return {"can_remove": False, "can_change_role": False, "assignable_roles": []}
    if has_global_permission(principal, Permission.MANAGE_ACL):
        assignable = list(roles)
        may_remove = True
    elif principal.is_service_account:
        assignable, may_remove = [], False
    else:
        assignable = [role for role in roles if can_grant(actor, role, current, floor=floor)]
        may_remove = can_grant(actor, current or Role.VIEWER, current, floor=floor)
    return {
        "can_remove": may_remove or is_self,
        "can_change_role": any(role != current for role in assignable),
        "assignable_roles": [role.db_value for role in assignable],
    }


def require_grant(session, principal: Principal, mfid: str, target: Role,
                  current: Optional[Role] = None, floor: Role = Role.ADMIN,
                  allow_peer: bool = True) -> None:
    """Raise 403 unless `principal` may set a grant on `mfid` to `target`.

    The cap binds on both ends. `floor` controls the minimum role that may
    manage grants, while `allow_peer` controls whether equal roles are within
    that authority.
    """

    if has_global_permission(principal, Permission.MANAGE_ACL):
        return
    if principal.is_service_account:
        raise HTTPException(status_code=403, detail="Access denied")

    actor = effective_role(principal, fetch_acl_rows(session, mfid))
    if not can_grant(
        actor,
        target,
        current,
        floor=floor,
        allow_peer=allow_peer,
    ):
        raise HTTPException(
            status_code=403,
            detail=(f"You hold {actor.name.lower() if actor else 'no role'} here "
                    f"and cannot grant {target.name.lower()}"))


def permission_filter(principal: Principal, resource_model,
                      permission: Permission = Permission.READ,
                      resource_id_column=None):
    """SQL filter restricting a list query to resources the caller may reach.

    Relies on min(a,b) >= r being equivalent to a >= r and b >= r: the standing
    side is filtered in Python, so only a single column comparison reaches SQL
    and useraccessgrouplink never has to be joined.
    """
    from sqlalchemy import exists, false, true
    from app.tables import ResourceACL

    if has_global_permission(principal, permission):
        return true()
    if (
        principal.is_service_account
        and THRESHOLDS[permission] > Role.CONTRIBUTOR
    ):
        return false()

    threshold = THRESHOLDS[permission]
    group_ids = principal.group_ids_at_or_above(threshold)
    if not group_ids:
        return false()
    if resource_id_column is None:
        resource_id_column = resource_model.unique_id

    # Set membership, not `role >= threshold`: the column is declared str, so `>=`
    # would compare alphabetically ('owner' >= 'viewer' is false). With at most
    # five roles the IN list is trivially indexable and depends on no enum ordering.
    allowed = [r.db_value for r in Role if r >= threshold]

    # correlate() pins the subquery to the outer model. Without it SQLAlchemy
    # auto-correlates ResourceACL too and the EXISTS ends up with no FROM
    # clause wherever the outer query already mentions that table.
    return (
        exists()
        .where(
            ResourceACL.mfid == resource_id_column,
            ResourceACL.accessgroup_id.in_(group_ids),
            ResourceACL.permission.in_(allowed),
        )
        .select_from(ResourceACL)
        .correlate(resource_model)
    )


def owner_affiliation_filter(principal: Principal, resource_model):
    from sqlalchemy import exists
    from app.tables import AccessGroup, ResourceACL
    from app.auth.permissions import AccessGroupType

    return (
        exists()
        .where(
            ResourceACL.mfid == resource_model.unique_id,
            ResourceACL.permission == Role.OWNER.db_value,
            ResourceACL.accessgroup_id == AccessGroup.id,
            AccessGroup.group_type == AccessGroupType.IDENTITY.value,
            AccessGroup.id.in_(_own_identity_group_ids(principal)),
        )
        .select_from(ResourceACL, AccessGroup)
        .correlate(resource_model)
    )


def member_affiliation_filter(principal: Principal, resource_model):
    """Resources the caller reaches through one of their own grants, not only because they are public
    or through instrument membership."""
    group_ids = [m.id for m in principal.groups
                 if m.group_name != PUBLIC_GROUP_NAME and m.group_type != AccessGroupType.INSTRUMENT_MEMBER.value
                 and m.role >= Role.VIEWER]
    return _group_grant_filter(group_ids, resource_model)


def instrument_affiliation_filter(principal: Principal, resource_model):
    """Datasets the caller reads as a member of the instrument they are assigned to."""
    group_ids = [m.id for m in principal.groups if m.group_type == AccessGroupType.INSTRUMENT_MEMBER.value]
    return _group_grant_filter(group_ids, resource_model)


def _group_grant_filter(group_ids, resource_model):
    from sqlalchemy import exists, false
    from app.tables import ResourceACL

    if not group_ids:
        return false()
    return (
        exists()
        .where(
            ResourceACL.mfid == resource_model.unique_id,
            ResourceACL.accessgroup_id.in_(group_ids),
            ResourceACL.permission.in_([r.db_value for r in Role if r >= Role.VIEWER]),
        )
        .select_from(ResourceACL)
        .correlate(resource_model)
    )


def resource_affiliation_filter(principal: Principal, resource_model, affiliation):
    from sqlalchemy import or_
    predicates = {
        "owner": owner_affiliation_filter,
        "member": member_affiliation_filter,
        "instrument": instrument_affiliation_filter,
    }
    return or_(*(predicates[value.value](principal, resource_model) for value in dict.fromkeys(affiliation)))


def project_member_filter(user_id: str, project_model, roles: Optional[Iterable[Role]] = None):
    """Projects where `user_id` stands in the project's own access group,
    optionally at one of `roles`."""
    from sqlalchemy import exists
    from app.tables import AccessGroup, User, UserAccessGroupLink
    from app.auth.permissions import AccessGroupType

    conditions = [
        AccessGroup.group_name == project_model.unique_id,
        AccessGroup.group_type == AccessGroupType.PROJECT.value,
        UserAccessGroupLink.accessgroup_id == AccessGroup.id,
        UserAccessGroupLink.user_id == User.id,
        User.unique_id == user_id,
    ]
    if roles:
        conditions.append(UserAccessGroupLink.role.in_([Role.from_db(r).db_value for r in roles]))
    return (
        exists()
        .where(*conditions)
        .select_from(AccessGroup, UserAccessGroupLink, User)
        .correlate(project_model)
    )


def project_owner_affiliation_filter(principal: Principal, project_model):
    return project_member_filter(principal.user_id, project_model, roles=(Role.OWNER,))


def access_group_permission_filter(accessgroup_id: int, resource_model,
                                   permission: Permission = Permission.READ):
    from sqlalchemy import exists
    from app.tables import ResourceACL

    threshold = THRESHOLDS[permission]
    allowed = [role.db_value for role in Role if role >= threshold]
    return (
        exists()
        .where(
            ResourceACL.mfid == resource_model.unique_id,
            ResourceACL.accessgroup_id == accessgroup_id,
            ResourceACL.permission.in_(allowed),
        )
        .select_from(ResourceACL)
        .correlate(resource_model)
    )


def project_scope_filter(session, caller: Principal, resource_model,
                         project_mfid: str, project_scope: str):
    from app.tables import AccessGroup, Project
    from app.auth.permissions import AccessGroupType

    if project_scope == "assigned":
        return resource_model.project_mfid == project_mfid

    project = session.exec(
        select(Project).where(Project.unique_id == project_mfid)
    ).one_or_none()
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project '{project_mfid}' not found")
    if (
        not has_global_permission(caller, Permission.READ)
        and caller.role_in(project.unique_id) is None
    ):
        raise HTTPException(status_code=403, detail="Not authorized to inspect project access")

    group = session.exec(
        select(AccessGroup).where(
            AccessGroup.group_name == project.unique_id,
            AccessGroup.group_type == AccessGroupType.PROJECT.value,
        )
    ).one_or_none()
    if group is None:
        raise HTTPException(
            status_code=409,
            detail=f"Project '{project.project_id}' has no project access group",
        )

    project_access = access_group_permission_filter(group.id, resource_model)
    if project_scope == "shared":
        return and_(
            project_access,
            resource_model.project_mfid.is_distinct_from(project_mfid),
        )
    return project_access


def require_platform_permission(principal: Principal, permission: PlatformPermission) -> None:
    """Raise 403 unless the caller's platform role allows `permission`."""
    if principal.may(permission):
        return
    raise HTTPException(status_code=403, detail="Not authorized")


STEP_UP_MAX_AGE = 600
def require_recent_authentication(principal: Principal) -> None:
    """Raise the RFC 9470 step-up challenge unless a session's sign-in is recent. API keys are exempt.
    A session approved with a device code is refused outright: if someone was tricked into approving
    it, it must not mint keys or change how anyone signs in."""
    if principal.credential != SESSION:
        return
    if principal.via_device:
        raise HTTPException(status_code=403, detail={"code": "browser_sign_in_required", "message": "This needs a sign-in in a browser on this device, not a device code"})
    now = datetime.datetime.now(datetime.timezone.utc)
    if principal.authenticated_at is not None and now - principal.authenticated_at <= timedelta(seconds=STEP_UP_MAX_AGE):
        return
    raise HTTPException(
        status_code=401,
        detail={"code": "insufficient_user_authentication", "max_age": STEP_UP_MAX_AGE},
        headers={"WWW-Authenticate": f'Bearer error="insufficient_user_authentication", error_description="Recent sign-in required", max_age="{STEP_UP_MAX_AGE}"'},
    )


def is_platform_admin(user) -> bool:
    """Whether `user`, a User row, holds the administrator role, in whatever mode they act."""
    return user.platform_role == PlatformRole.ADMIN.value


def is_last_active_admin(session, user) -> bool:
    """Whether no active human administrator other than `user` remains. Locks every one of their rows,
    so two administrators removing each other cannot both succeed."""
    active_admins = session.exec(
        select(User.id)
        .where(User.platform_role == PlatformRole.ADMIN.value, User.is_service_account == False, User.disabled_at == None)  # noqa: E711, E712
        .order_by(User.id)
        .with_for_update()
    ).all()
    return not any(admin_id != user.id for admin_id in active_admins)


def require_human_admin_safeguard(principal: Principal, target, *, makes_admin: bool = False) -> None:
    """Changes to a human administrator, or that make someone one, need a person at a browser: an
    API key is refused, even the administrator's own, and a session needs a recent sign-in."""
    if target is None or target.is_service_account:
        return
    if not is_platform_admin(target) and not makes_admin:
        return
    require_recent_session(principal, "Changing a human administrator needs a browser sign-in, not an API key")


def require_recent_session(principal: Principal, message: str) -> None:
    """For actions that need a person at a browser: API keys get 403, and a session needs a recent sign-in."""
    if principal.credential != SESSION:
        raise HTTPException(status_code=403, detail={"code": "hub_session_required", "message": message})
    require_recent_authentication(principal)


def require_credential_change(principal: Principal, *, target) -> None:
    """Who may change how `target` signs in. Your own: a browser session with a recent sign-in, never
    an API key or a device-code session. Someone else's: a platform administrator, whose API key works
    for ordinary people, while any human administrator's needs a browser session with a recent sign-in."""
    if principal.is_user(target):
        require_recent_session(principal, "Changing how you sign in needs a browser session with a recent sign-in, not an API key")
        return
    require_platform_permission(principal, PlatformPermission.UPDATE_USER_SIGN_IN)
    require_recent_authentication(principal)
    require_human_admin_safeguard(principal, target)


def require_self_or_permission(principal: Principal, user, permission: PlatformPermission) -> None:
    """Raise 403 unless the caller is `user`, a User row or None, or their platform role allows `permission`."""
    if principal.is_user(user):
        return
    require_platform_permission(principal, permission)


def caller_row(session, principal: Principal, *, for_update: bool = False):
    """The caller's own User row, found by internal key."""

    if principal.internal_user_id is None:
        return None
    query = select(User).where(User.id == principal.internal_user_id)
    return session.exec(query.with_for_update() if for_update else query).one_or_none()


def is_caller(column, principal: Principal):
    """SQL test that `column` holds the caller's internal key. False for a caller without one,
    where `column == None` would match every row with no person."""
    from sqlalchemy import false

    return column == principal.internal_user_id if principal.internal_user_id is not None else false()


def _own_identity_group_ids(principal: Principal):
    from app.tables import UserAccessGroupLink

    return select(UserAccessGroupLink.accessgroup_id).where(
        is_caller(UserAccessGroupLink.user_id, principal),
        UserAccessGroupLink.role == Role.OWNER.db_value,
    )


def resolve_access_principal(
    session,
    caller: Principal,
    user_ref: Optional[str],
    *,
    allow_global_contributor: bool = False,
) -> Principal:
    if user_ref is None:
        return caller

    from app.services.users import resolve_user_by_identifier

    user = resolve_user_by_identifier(session, user_ref)
    if not (
        allow_global_contributor
        and has_global_permission(caller, Permission.READ)
    ):
        require_self_or_permission(caller, user, PlatformPermission.READ_USER)
    if caller.is_user(user):
        return caller
    return load_principal(session, user.id)


def access_selector_filter(session, caller: Principal, resource_model,
                           user_refs: Optional[Sequence[str]] = None,
                           project_refs: Optional[Sequence[str]] = None,
                           max_selectors: int = 10):
    from app.tables import AccessGroup
    from app.auth.permissions import AccessGroupType
    from app.services.resources.projects import resolve_project_reference

    requested_users = list(user_refs or ())
    requested_projects = list(project_refs or ())
    if len(requested_users) + len(requested_projects) > max_selectors:
        raise HTTPException(
            status_code=422,
            detail=f"At most {max_selectors} access selectors may be provided",
        )

    filters = [permission_filter(caller, resource_model)]
    seen = set()

    for user_ref in requested_users:
        principal = resolve_access_principal(
            session,
            caller,
            user_ref,
            allow_global_contributor=True,
        )
        key = ("user", principal.user_id)
        if key in seen:
            continue
        seen.add(key)
        filters.append(permission_filter(principal, resource_model))

    for project_ref in requested_projects:
        project = resolve_project_reference(project_ref, session)
        if project is None:
            raise HTTPException(status_code=404, detail=f"Project '{project_ref}' not found")
        if (
            not has_global_permission(caller, Permission.READ)
            and caller.role_in(project.unique_id) is None
        ):
            raise HTTPException(status_code=403, detail="Not authorized to inspect project access")
        key = ("project", project.unique_id)
        if key in seen:
            continue
        seen.add(key)
        group = session.exec(
            select(AccessGroup).where(
                AccessGroup.group_name == project.unique_id,
                AccessGroup.group_type == AccessGroupType.PROJECT.value,
            )
        ).one_or_none()
        if group is None:
            raise HTTPException(
                status_code=409,
                detail=f"Project '{project.project_id}' has no project access group",
            )
        filters.append(access_group_permission_filter(group.id, resource_model))

    return and_(*filters)
