"""What the caller may do to a record: one policy per record type, applied by every route that returns capabilities."""
from dataclasses import dataclass
from typing import Optional

from sqlmodel import Session

from app.models.resource import ResourceCapabilities
from app.auth.authorization import fetch_acl_rows
from app.auth.permissions import Permission, Principal, Role, access_role, can_grant, has_permission, may_view_access


@dataclass(frozen=True)
class CapabilityPolicy:
    status_permission: Optional[Permission]
    request_deletion_with: Permission
    holds_files: bool = False
    has_assigned_records: bool = False
    grant_roles: tuple = (Role.ADMIN, Role.EDITOR, Role.CONTRIBUTOR, Role.VIEWER)


POLICIES = {
    "dataset": CapabilityPolicy(None, Permission.CREATE, holds_files=True),
    "sample": CapabilityPolicy(None, Permission.CREATE),
    "project": CapabilityPolicy(Permission.EDIT, Permission.DELETE, has_assigned_records=True),
    "instrument": CapabilityPolicy(Permission.EDIT, Permission.DELETE, has_assigned_records=True,
                                   grant_roles=(Role.ADMIN, Role.EDITOR, Role.VIEWER)),
}


def record_capabilities(session: Session, principal: Principal, resource_type: str, mfid: str, *,
                        acl_rows=None, deletion_requested: Optional[bool] = None) -> ResourceCapabilities:
    from app.services.resources.deletion import has_deletion_blockers
    from app.services.resources.pending_deletion import get_active_deletion_request

    policy = POLICIES[resource_type]
    if acl_rows is None:
        acl_rows = fetch_acl_rows(session, mfid)

    def may(permission: Optional[Permission]) -> bool:
        return permission is not None and has_permission(principal, acl_rows, permission)

    actor = access_role(principal, acl_rows)
    max_grant_role = next((role.db_value for role in policy.grant_roles if can_grant(actor, role)), None)
    may_delete, may_request_deletion = may(Permission.HARD_DELETE), may(policy.request_deletion_with)
    if may_request_deletion and policy.has_assigned_records and has_deletion_blockers(session, resource_type, mfid):
        may_delete = may_request_deletion = False
    may_delete_files = policy.holds_files and may(Permission.DELETE)
    if may_request_deletion or may_delete_files:
        if deletion_requested is None:
            deletion_requested = get_active_deletion_request(session, mfid) is not None
        may_request_deletion = may_request_deletion and not deletion_requested
        may_delete_files = may_delete_files and not deletion_requested

    return ResourceCapabilities(
        can_edit=may(Permission.EDIT),
        can_manage_access=max_grant_role is not None,
        can_view_access=may_view_access(principal, acl_rows),
        can_change_status=may(policy.status_permission),
        can_transfer=may(Permission.TRANSFER),
        can_delete=may_delete,
        can_delete_files=may_delete_files,
        can_request_deletion=may_request_deletion,
        max_grant_role=max_grant_role,
    )
