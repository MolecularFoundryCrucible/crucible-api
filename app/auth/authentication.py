"""Who is calling: the bearer token or API key on a request, resolved to a Principal."""
from typing import Annotated, Optional
import logging
import os
import hashlib
import threading
import datetime
from dataclasses import replace
from cachetools import TTLCache

logger = logging.getLogger(__name__)

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_secret
from app.api.dependencies import get_engine
from app.tables import ApiKey
from app.auth.tokens import ACCESS_PREFIX, DEVICE_CODE, InvalidGrant, access_token_family
from app.auth.api_keys import find_api_key, status_of
from app.services.activity import record_caller_activity
from app.auth.permissions import (
    PUBLIC_GROUP_NAME, SESSION, AccessGroupType, GroupMembership, PlatformRole,
    Principal, PrivilegeMode, PrivilegeModeSource, Role, resolve_authorization_context)
from sqlmodel import Session, select

# ====== Constants
security = HTTPBearer()
PRIVILEGE_MODE_HEADER = "Crucible-Privilege-Mode"

# ====== Auth cache
# Positive-only cache of validated API keys -> the user they belong to, so the key lookup is skipped.
# The user's role and group memberships are read on every request, so grants and removals take effect
# at once everywhere. Per-worker and per-pod: a revoked or rotated key stays valid for up to the TTL.
_AUTH_CACHE_TTL = int(os.environ.get("AUTH_CACHE_TTL", "60"))
_AUTH_CACHE_MAXSIZE = int(os.environ.get("AUTH_CACHE_MAXSIZE", "10000"))
_auth_cache = TTLCache(maxsize=_AUTH_CACHE_MAXSIZE, ttl=_AUTH_CACHE_TTL)
_auth_cache_lock = threading.Lock()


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


def _auth_cache_key(apikey: str) -> str:
    return hashlib.sha256(apikey.encode()).hexdigest()


def forget_cached_key_hash(digest: str) -> None:
    """The cache is keyed by the key's SHA-256, so a key known only by its hash can be dropped."""
    with _auth_cache_lock:
        _auth_cache.pop(digest, None)


def forget_cached_keys(session, user_id: int) -> None:
    """Drop this person's keys from this worker's auth cache. Other workers follow within the
    cache lifetime."""
    for digest in session.exec(select(ApiKey.key_hash).where(ApiKey.user_id == user_id)).all():
        forget_cached_key_hash(digest)


def get_secret_key() -> str:
    return get_secret("CRUCIBLE_SECRET_KEY")


def find_key(credentials, engine):
    """The active ApiKey for the presented key, found by its hash. Raises 401 for a key that is
    unknown, expired or revoked, alike."""
    with Session(engine) as session:
        api_acct = find_api_key(session, credentials.credentials)
        if api_acct is None or status_of(api_acct) != "active":
            # Return an identical response whether the key never existed, expired or was revoked,
            # so the error can't be used to probe keys. Details go to the server log only.
            if api_acct is not None:
                logger.warning("%s API key presented (user=%s, key=%s)", status_of(api_acct).capitalize(), api_acct.user_id, api_acct.id)
            raise HTTPException(status_code=401, detail="Invalid or expired API key.")
        session.commit()
        session.refresh(api_acct)
        session.expunge(api_acct)
    return api_acct


def authenticate_user(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(security)],
) -> Principal:
    """Resolve the caller to a Principal. Raises 401 if the key is invalid."""
    return _authorize_user(credentials)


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


def _authorize_user(credentials: HTTPAuthorizationCredentials) -> Principal:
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

    cache_key = _auth_cache_key(apikey)
    with _auth_cache_lock:
        user_id = _auth_cache.get(cache_key)
    if user_id is None:
        user_id = find_key(credentials, engine).user_id  # raises 401 on invalid/expired
        with _auth_cache_lock:
            _auth_cache[cache_key] = user_id

    with Session(engine) as session:
        result = load_principal(session, user_id, active_only=True)

    record_caller_activity(engine, result.user_id, apikey)
    return result


def load_principal(session, user_id: Optional[int], active_only: bool = False) -> Principal:
    """Build a Principal from the database in two queries, the user's columns and their memberships.
    With active_only, a disabled or pending user gets 401."""
    from app.tables import AccessGroup, User, UserAccessGroupLink

    user = session.exec(
        select(User.id, User.unique_id, User.platform_role, User.is_service_account, User.disabled_at, User.pending_at)
        .where(User.id == user_id)
    ).first() if user_id is not None else None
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
