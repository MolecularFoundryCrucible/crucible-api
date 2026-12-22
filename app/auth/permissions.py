"""Pure permission model — no database, no HTTP, no FastAPI.

Everything here is a plain value or a function over plain values, which is what
makes the combinatorial matrix in tests/access/test_permissions.py cheap to run
exhaustively. What each role allows is declared in app.auth.catalog, and the
fetch-and-raise layer lives in app.auth.authorization.

Design reference: docs/permissions.md
"""
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Iterable, Optional

from app.auth.catalog import DELETION_RULES, PLATFORM_ROLES, THRESHOLDS, Permission, PlatformPermission, PlatformRole, PlatformRoleDefinition, Role

PUBLIC_GROUP_NAME = "public"


class PrivilegeMode(str, Enum):
    NORMAL = "normal"
    ELEVATED = "elevated"


class PrivilegeModeSource(str, Enum):
    DEFAULT = "default"
    EXPLICIT = "explicit"
    COMPATIBILITY_DEFAULT = "compatibility_default"


class AccessGroupType(str, Enum):
    IDENTITY = "identity"
    PROJECT = "project"
    INSTRUMENT = "instrument"
    INSTRUMENT_MEMBER = "instrument_member"
    CUSTOM = "custom"
    SYSTEM = "system"


@dataclass(frozen=True)
class GroupMembership:
    """A principal's standing in one access group."""
    id: int
    group_name: str
    role: Role
    group_type: Optional[str] = None


API_KEY = "api_key"
SESSION = "session"


@dataclass(frozen=True)
class Principal:
    """The caller, as an authorization decision sees them.

    Frozen and ORM-free: safe to share across threads via the auth cache, and
    constructible in a test without a database.
    """
    user_id: str
    platform_role: PlatformRole = PlatformRole.NONE
    is_service_account: bool = False
    groups: tuple[GroupMembership, ...] = ()
    credential: str = API_KEY
    authenticated_at: Optional[datetime] = None
    session_family_id: Optional[str] = None
    client_id: Optional[str] = None
    internal_user_id: Optional[int] = None
    via_device: bool = False

    def is_user(self, user) -> bool:
        """Whether `user`, a User row, is the caller. Compares the internal key, which never
        changes, rather than unique_id."""
        return user is not None and self.has_user_id(user.id)

    def has_user_id(self, user_id) -> bool:
        return self.internal_user_id is not None and user_id == self.internal_user_id

    @property
    def _platform(self) -> PlatformRoleDefinition:
        return PLATFORM_ROLES[self.platform_role]

    def may(self, permission: PlatformPermission) -> bool:
        return permission in self._platform.permissions

    @property
    def record_role_everywhere(self) -> Optional[Role]:
        """The role the caller's platform role gives on every record."""
        return self._platform.record_role

    @property
    def has_elevated_role(self) -> bool:
        """Whether a role that applies only in elevated mode is in effect."""
        return self._platform.needs_elevation

    @property
    def can_elevate(self) -> bool:
        return self.has_elevated_role and not self.is_service_account

    def in_normal_mode(self) -> "Principal":
        return replace(self, platform_role=PlatformRole.NONE) if self.has_elevated_role else self

    def role_in(self, group_name: str) -> Optional[Role]:
        for m in self.groups:
            if m.group_name == group_name:
                return m.role
        return None

    def group_ids_at_or_above(self, role: Role) -> list[int]:
        """Group ids whose standing alone clears `role`.

        min(a,b) >= r iff a >= r and b >= r, so filtering here lets the SQL side
        compare one column instead of joining useraccessgrouplink.
        """
        return [m.id for m in self.groups if m.role >= role]


@dataclass(frozen=True)
class AuthorizationContext:
    actor: Principal
    principal: Principal
    privilege_mode: PrivilegeMode
    mode_source: PrivilegeModeSource

    @property
    def can_elevate(self) -> bool:
        return self.actor.can_elevate


def resolve_authorization_context(
    actor: Principal,
    requested_mode: Optional[PrivilegeMode],
) -> AuthorizationContext:
    if requested_mode is PrivilegeMode.ELEVATED and not actor.can_elevate:
        raise PermissionError("Caller is not eligible for elevated mode")

    if requested_mode is None:
        if actor.has_elevated_role and actor.credential != SESSION:
            return AuthorizationContext(
                actor=actor,
                principal=actor,
                privilege_mode=PrivilegeMode.ELEVATED,
                mode_source=PrivilegeModeSource.COMPATIBILITY_DEFAULT,
            )
        return AuthorizationContext(
            actor=actor,
            principal=actor.in_normal_mode(),
            privilege_mode=PrivilegeMode.NORMAL,
            mode_source=PrivilegeModeSource.DEFAULT,
        )

    return AuthorizationContext(
        actor=actor,
        principal=actor.in_normal_mode() if requested_mode is PrivilegeMode.NORMAL else actor,
        privilege_mode=requested_mode,
        mode_source=PrivilegeModeSource.EXPLICIT,
    )


def effective_role(
    principal: Principal,
    acl_rows: Iterable[tuple[int, Role]],
) -> Optional[Role]:
    """MAX over the principal's groups of MIN(standing, grant).

    `acl_rows` is (accessgroup_id, granted_role) for one resource. None means no
    access — there is no rung below viewer.

    MIN keeps sharing safe (everyone is `owner` of their own ORCID group, so a
    viewer share must cap). MAX makes ownership survive leaving a project.
    A platform role is deliberately not considered here — bypass is never an
    effective role.
    """
    grants: dict[int, Role] = {}
    for group_id, granted in acl_rows:
        granted = Role.from_db(granted)
        # Keep the strongest if a group appears twice. The composite primary key
        # on (mfid, accessgroup_id) makes that impossible from resourceacl
        # itself, but acl_rows may arrive from a join that fans out, and
        # silently taking the last row would under-grant.
        if group_id not in grants or granted > grants[group_id]:
            grants[group_id] = granted

    if not grants:
        return None

    best: Optional[Role] = None
    for membership in principal.groups:
        grant = grants.get(membership.id)
        if grant is None:
            continue
        reachable = min(Role.from_db(membership.role), grant)
        if best is None or reachable > best:
            best = reachable
    return best


def record_role(principal: Principal, acl_rows: Iterable[tuple[int, Role]]) -> Optional[Role]:
    """The caller's own role on a record, for display: effective_role without public access, which is
    visibility rather than a role."""
    public_ids = {m.id for m in principal.groups if m.group_name == PUBLIC_GROUP_NAME}
    return effective_role(principal, [(gid, role) for gid, role in acl_rows if gid not in public_ids])


def _with_platform_role(principal: Principal, role: Optional[Role]) -> Optional[Role]:
    if principal.is_service_account and role is not None:
        role = min(role, Role.CONTRIBUTOR)
    everywhere = principal.record_role_everywhere
    return max((r for r in (role, everywhere) if r is not None), default=None)


def access_role(principal: Principal, acl_rows: Iterable[tuple[int, Role]]) -> Optional[Role]:
    """The role that decides what the caller may do to a record: the higher of what grants give, at
    most contributor for a service account, and what their platform role gives on every record."""
    return _with_platform_role(principal, effective_role(principal, acl_rows))


def _allows(role: Optional[Role], permission: Permission) -> bool:
    return role is not None and role >= THRESHOLDS[permission]


def has_permission(principal: Principal, acl_rows: Iterable[tuple[int, Role]], permission: Permission) -> bool:
    """Whether the caller may perform `permission` on the record with these grants."""
    return _allows(access_role(principal, acl_rows), permission)


def has_project_permission(principal: Principal, project_mfid: str, permission: Permission) -> bool:
    """has_permission for a project, decided from membership without reading its grants. Public access
    does not count."""
    return _allows(_with_platform_role(principal, principal.role_in(project_mfid)), permission)


def has_global_permission(principal: Principal, permission: Permission) -> bool:
    """Whether the caller may perform `permission` on every record. For decisions about no single
    record; has_permission already includes it."""
    return _allows(principal.record_role_everywhere, permission)


def may_view_access(principal: Principal, acl_rows: Iterable[tuple[int, Role]]) -> bool:
    """Whether the caller may see the grants on a record."""
    return has_global_permission(principal, Permission.MANAGE_ACL) or record_role(principal, acl_rows) is not None


def may_view_members(principal: Principal, acl_rows: Iterable[tuple[int, Role]]) -> bool:
    """Whether the caller may see the members and settings of a project or instrument: they hold a role
    on it other than through public access, or a platform role that reads every record."""
    return has_global_permission(principal, Permission.READ) or record_role(principal, acl_rows) is not None


def may_review_deletion(principal: Principal, resource_type: Optional[str], acl_rows: Iterable[tuple[int, Role]]) -> bool:
    """Whether the caller may approve or reject the deletion of this record."""
    rule = DELETION_RULES.get(resource_type)
    return rule is not None and has_permission(principal, acl_rows, rule.review)


def may_read_deletion_request(principal: Principal, requester_user_id: Optional[int], resource_type: Optional[str],
                              acl_rows: Iterable[tuple[int, Role]]) -> bool:
    """Whether the caller may see who requested a record's deletion and why: the requester and those who can review it."""
    return principal.has_user_id(requester_user_id) or may_review_deletion(principal, resource_type, acl_rows)


def can_grant(actor_role: Optional[Role], target_role: Role, current_role: Optional[Role] = None) -> bool:
    """Whether `actor_role` may set an entry to `target_role`, replacing `current_role`. Needs the
    role that manages access, and neither role may be above the actor's own: an admin can neither
    mint an owner nor overwrite one."""
    if not _allows(actor_role, Permission.MANAGE_ACL):
        return False
    return target_role <= actor_role and (current_role is None or current_role <= actor_role)
