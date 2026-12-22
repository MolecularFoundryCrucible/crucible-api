"""What every role allows. Roles and permissions are declared here and nowhere else: the rest of the
code asks whether the caller holds a permission and never tests the name of a role.

Record roles are held on one project, instrument, dataset or sample; THRESHOLDS gives the lowest that
allows each action. Platform roles are held by an account; PLATFORM_ROLES gives what each allows.

Design reference: docs/permissions.md
"""
from dataclasses import dataclass
from enum import Enum, IntEnum
from types import MappingProxyType
from typing import Mapping, Optional


class Role(IntEnum):
    """Mirrors the Postgres `resource_role` enum. Ascending order is load-bearing:
    comparisons and min() are the model."""
    VIEWER = 1
    CONTRIBUTOR = 2
    EDITOR = 3
    ADMIN = 4
    OWNER = 5

    @property
    def db_value(self) -> str:
        return self.name.lower()

    @classmethod
    def from_db(cls, value) -> "Role":
        if isinstance(value, cls):
            return value
        return cls[str(value).upper()]


class Permission(str, Enum):
    """An action on one record."""
    READ = "read"
    CREATE = "create"
    EDIT = "edit"
    DELETE = "delete"
    HARD_DELETE = "hard_delete"
    MANAGE_ACL = "manage_acl"
    TRANSFER = "transfer"


# Read-only: a mutable module-level dict of security thresholds is one stray assignment away from
# silently lowering every check in the process.
THRESHOLDS: Mapping[Permission, Role] = MappingProxyType({
    Permission.READ: Role.VIEWER,
    Permission.CREATE: Role.CONTRIBUTOR,
    Permission.EDIT: Role.EDITOR,
    Permission.DELETE: Role.ADMIN,
    Permission.HARD_DELETE: Role.OWNER,
    Permission.MANAGE_ACL: Role.ADMIN,
    Permission.TRANSFER: Role.OWNER,
})


@dataclass(frozen=True)
class DeletionRule:
    """What requesting a record's deletion takes, and what approving or rejecting the request takes."""
    request: Permission
    review: Permission


DELETION_RULES: Mapping[str, DeletionRule] = MappingProxyType({
    "dataset": DeletionRule(request=Permission.CREATE, review=Permission.DELETE),
    "sample": DeletionRule(request=Permission.CREATE, review=Permission.DELETE),
    "project": DeletionRule(request=Permission.DELETE, review=Permission.HARD_DELETE),
    "instrument": DeletionRule(request=Permission.DELETE, review=Permission.HARD_DELETE),
})


class PlatformPermission(str, Enum):
    """An action that no single record decides."""
    CREATE_PROJECT = "create_project"
    CREATE_INSTRUMENT = "create_instrument"
    CREATE_PROJECT_FOR_OTHERS = "create_project_for_others"
    CREATE_INSTRUMENT_FOR_OTHERS = "create_instrument_for_others"
    CREATE_RECORD_FOR_OTHERS = "create_record_for_others"  # datasets and samples
    UPDATE_PROPOSAL_SYNC = "update_proposal_sync"
    USE_RESERVED_NAME = "use_reserved_name"  # reserved usernames and project ids

    READ_USER = "read_user"  # private fields, disabled and waiting accounts, another person's access
    CREATE_USER = "create_user"
    UPDATE_USER = "update_user"  # edit, disable, enable
    APPROVE_USER = "approve_user"  # approve or reject a waiting account
    READ_USER_SIGN_IN = "read_user_sign_in"  # another account's logins, sessions, API keys (never the keys themselves) and history
    UPDATE_USER_SIGN_IN = "update_user_sign_in"  # another account's password, logins, sessions and API keys
    UPDATE_PLATFORM_ROLE = "update_platform_role"

    READ_SERVICE_ACCOUNT = "read_service_account"
    CREATE_SERVICE_ACCOUNT = "create_service_account"
    ROTATE_SERVICE_ACCOUNT_KEY = "rotate_service_account_key"

    READ_WORKER = "read_worker"
    REGISTER_POSTPROCESSING_WORKER = "register_postprocessing_worker"
    DELETE_WORKER = "delete_worker"  # another account's registration
    DELETE_WORKER_DEPLOYMENT = "delete_worker_deployment"

    READ_DELETION_AUDIT = "read_deletion_audit"


class PlatformRole(str, Enum):
    NONE = "none"
    CONTRIBUTOR = "contributor"
    SUPPORT = "support"
    ADMIN = "admin"


@dataclass(frozen=True)
class PlatformRoleDefinition:
    permissions: frozenset[PlatformPermission]
    record_role: Optional[Role] = None  # held on every record; never counts as membership or ownership
    needs_elevation: bool = False  # applies only in elevated mode


_BASIC = frozenset({PlatformPermission.CREATE_PROJECT, PlatformPermission.CREATE_INSTRUMENT})

PLATFORM_ROLES: Mapping[PlatformRole, PlatformRoleDefinition] = MappingProxyType({
    PlatformRole.NONE: PlatformRoleDefinition(_BASIC),
    PlatformRole.CONTRIBUTOR: PlatformRoleDefinition(_BASIC | {PlatformPermission.CREATE_RECORD_FOR_OTHERS}, record_role=Role.CONTRIBUTOR),
    PlatformRole.SUPPORT: PlatformRoleDefinition(_BASIC | {PlatformPermission.READ_WORKER}),
    PlatformRole.ADMIN: PlatformRoleDefinition(frozenset(PlatformPermission), record_role=Role.OWNER, needs_elevation=True),
})
