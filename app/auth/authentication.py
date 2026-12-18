"""Who is calling: the bearer token or API key on a request, resolved to a Principal."""
from typing import Annotated, Optional
import logging
import datetime
from dataclasses import replace

logger = logging.getLogger(__name__)

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_secret
from app.api.dependencies import get_engine
from app.tables import ApiKey
from app.auth.tokens import ACCESS_PREFIX, DEVICE_CODE, InvalidGrant, access_token_family
from app.auth.api_keys import active, presented_hash
from app.services.activity import record_caller_activity
from app.auth.permissions import (
    PUBLIC_GROUP_NAME, SESSION, AccessGroupType, GroupMembership, PlatformRole,
    Principal, PrivilegeMode, PrivilegeModeSource, Role, resolve_authorization_context)
from sqlmodel import Session, select

# ====== Constants
security = HTTPBearer()
PRIVILEGE_MODE_HEADER = "Crucible-Privilege-Mode"

# Resolved once per process: the public group row is created by the phase 1
# migration and never changes.
_UNSET = object()
_PUBLIC_GROUP_ID = _UNSET


def _standing(value) -> Role:
    """Group standing from the database, failing closed to viewer on null or
    garbage. Null means the backfill has not reached this row."""
    if value is None:
        return Role.VIEWER
    try:
        return Role.from_db(value)
    except KeyError:
        logger.warning("Unknown role %r on useraccessgrouplink; treating as viewer", value)
        return Role.VIEWER


def _platform_role(value) -> PlatformRole:
    if value is None:
        return PlatformRole.NONE
    try:
        return PlatformRole(value)
    except ValueError:
        logger.warning("Unknown platform_role %r; treating as none", value)
        return PlatformRole.NONE


def get_secret_key() -> str:
    return get_secret("CRUCIBLE_SECRET_KEY")


def authenticate_user(credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)]) -> Principal:
    """Resolve the caller's API key or session token to a Principal; 401 when it is invalid or expired."""
    engine = get_engine()
    apikey = credentials.credentials
    if apikey.startswith(ACCESS_PREFIX):
        with Session(engine) as session:
            try:
                family = access_token_family(session, apikey)
            except InvalidGrant:
                raise HTTPException(status_code=401, detail="Invalid or expired API credential.")
            authenticated_at = family.auth_time.replace(tzinfo=family.auth_time.tzinfo or datetime.timezone.utc) if family.auth_time else None
            principal = replace(load_principal(session, family.user_id), credential=SESSION, authenticated_at=authenticated_at, session_family_id=family.id, client_id=family.client_id,
                                via_device=family.grant_type == DEVICE_CODE)
        record_caller_activity(engine, principal.user_id)
        return principal

    with Session(engine) as session:
        result = load_key_principal(session, apikey)

    record_caller_activity(engine, result.user_id, apikey)
    return result


def authorize_user(
    request: Request,
    principal: Annotated[Principal, Depends(authenticate_user)],
    privilege_mode: Annotated[
        Optional[PrivilegeMode],
        Header(
            alias=PRIVILEGE_MODE_HEADER,
            description=(
                "Select normal ACL-derived authorization or explicit "
                "platform-administrator elevation. When omitted, an administrator's API key "
                "is elevated and a browser session is normal."
            ),
        ),
    ] = None,
) -> Principal:
    request.state.authenticated_actor = principal
    request.state.requested_privilege_mode = privilege_mode
    try:
        context = resolve_authorization_context(principal, privilege_mode)
    except PermissionError:
        request.state.privilege_mode_source = PrivilegeModeSource.EXPLICIT
        raise HTTPException(
            status_code=403,
            detail="Caller is not eligible for elevated privilege mode",
        )
    request.state.authorization_context = context
    return context.principal


def _user_columns():
    from app.tables import User

    return select(User.id, User.unique_id, User.platform_role, User.is_service_account, User.disabled_at, User.pending_at)


def load_key_principal(session, presented: str) -> Principal:
    """The Principal holding this API key, read with the key on every request so a revoked or expired
    key is refused at once on every worker. A key that is unknown, revoked or expired, or whose
    account is disabled or pending, gets the same 401."""
    from app.tables import User

    digest = presented_hash(presented)
    user = session.exec(_user_columns().join(ApiKey, ApiKey.user_id == User.id).where(ApiKey.key_hash == digest, active())).first() if digest else None
    if user is None and digest:
        stored = session.exec(select(ApiKey.id, ApiKey.user_id, ApiKey.revoked_at, ApiKey.expires_at).where(ApiKey.key_hash == digest)).first()
        if stored is not None:
            logger.warning("%s API key presented (user=%s, key=%s)", "Revoked" if stored.revoked_at is not None else "Expired", stored.user_id, stored.id)
    return _principal(session, user, active_only=True)


def load_principal(session, user_id: Optional[int], active_only: bool = False) -> Principal:
    """Build a Principal from the database in two queries, the user's columns and their memberships.
    With active_only, a disabled or pending user gets 401."""
    from app.tables import User

    user = session.exec(_user_columns().where(User.id == user_id)).first() if user_id is not None else None
    return _principal(session, user, active_only)


def _principal(session, user, active_only: bool) -> Principal:
    from app.tables import AccessGroup, UserAccessGroupLink

    if user is None or (active_only and (user.disabled_at is not None or user.pending_at is not None)):
        raise HTTPException(status_code=401, detail="Invalid or expired API key.")

    # One query against the link rows rather than user.accessgroups, because the
    # standing lives on the link, not on the group.
    rows = session.exec(
        select(AccessGroup.id, AccessGroup.group_name, UserAccessGroupLink.role, AccessGroup.group_type)
        .join(UserAccessGroupLink,
              UserAccessGroupLink.accessgroup_id == AccessGroup.id)
        .where(UserAccessGroupLink.user_id == user.id)
    ).all()

    groups = [
        GroupMembership(id=gid, group_name=name, role=_standing(role), group_type=group_type)
        for gid, name, role, group_type in rows
    ]

    # Inject the virtual public group. Membership is never stored — every
    # principal is in it, always at viewer, so min() caps any grant at viewer
    # and world-writable stays unrepresentable.
    #
    # This is what preserves the old `Resource.public == True` shortcut: the
    # pre-role check granted read to anyone on a public resource, and without
    # this injection everyone would lose that at cutover. Anything enumerating
    # "which groups am I in" must use Principal.real_group_names().
    public_id = _public_group_id(session)
    if public_id is not None and not any(g.id == public_id for g in groups):
        groups.append(GroupMembership(id=public_id, group_name=PUBLIC_GROUP_NAME,
                                      role=Role.VIEWER, group_type=AccessGroupType.SYSTEM.value))

    # Plain, immutable data that does not depend on the closed session.
    return Principal(
        user_id=user.unique_id,
        internal_user_id=user.id,
        platform_role=_platform_role(user.platform_role),
        is_service_account=bool(user.is_service_account),
        groups=tuple(groups),
    )


def _public_group_id(session) -> Optional[int]:
    """Id of the virtual public group, cached for the process. None before the
    phase 1 migration, making injection a no-op rather than an error."""
    global _PUBLIC_GROUP_ID
    if _PUBLIC_GROUP_ID is _UNSET:
        from app.tables import AccessGroup
        _PUBLIC_GROUP_ID = session.exec(
            select(AccessGroup.id).where(AccessGroup.group_name == PUBLIC_GROUP_NAME)
        ).first()
    return _PUBLIC_GROUP_ID


# ====== Role-based checks
