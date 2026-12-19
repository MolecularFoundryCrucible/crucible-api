from datetime import datetime, timezone

from sqlmodel import Session, select

from app.auth.events import AuthEventType, record_event
from app.auth.identity import FirstSignInLost, IdentityTaken, ensure_identity, find_identity
from app.config import ORCID_ISSUERS
from app.utils.general import is_orcid
from app.tables import User
from app.auth.permissions import AccessGroupType, Role
from app.models.fields import PERSON_NAME_MAX
from app.services.users import provision_user, sql_add_user_to_access_group

NOT_LINKED = "not_linked"
UNLINKED_ORCID = "unlinked_orcid"
WRONG_USER = "wrong_user"
IDENTITY_TAKEN = "identity_taken"
SERVICE_ACCOUNT = "service_account"
DISABLED = "disabled"


class AccountPending(Exception):
    """The person proved who they are, and their account waits for an administrator's approval.
    Raised after the account is saved, so nothing about it is shown before proof of identity."""


class SignInRefused(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _existing_person(session: Session, issuer: str, subject: str) -> User | None:
    """Who this login belongs to."""
    orcid_provider = issuer in ORCID_ISSUERS
    # Read the user row first: a simultaneous first sign-in commits the user and identity together,
    # so once its user is visible, the identity read below sees its identity too.
    unlinked = orcid_provider and session.exec(select(User.id).where(User.unique_id == subject)).first() is not None
    identity = find_identity(session, issuer, subject)
    if identity is not None:
        return session.get(User, identity.user_id)
    if unlinked:
        raise SignInRefused(UNLINKED_ORCID)
    return None


class ReviewNeeded(Exception):
    """Someone new may get an account, once they have reviewed their details."""


def resolve_sign_in(session: Session, issuer: str, subject: str, given_name: str | None, family_name: str | None, *, registration: str, required_user: str | None = None, client_id: str | None = None, username: str | None = None, review: bool = False) -> User:
    """The one answer to "who is this person", for every sign-in path. Matches only the exact issuer
    and subject, never email, username or name. Raises SignInRefused. Runs in the caller's transaction.
    `registration` is the provider's rule for someone new: `closed` refuses them, `approval` creates
    an account that waits, and `open` one that works. A returned user with `pending_at` set is
    waiting: callers commit and issue them nothing. With review, someone new raises ReviewNeeded
    instead of getting an account; the reviewed names and `username` then create it."""
    user = _existing_person(session, issuer, subject)
    if user is not None and user.disabled_at is not None:
        raise SignInRefused(DISABLED)
    if required_user is not None and (user is None or user.unique_id != required_user):
        raise SignInRefused(WRONG_USER)
    if user is not None and user.is_service_account:
        raise SignInRefused(SERVICE_ACCOUNT)
    orcid_login = issuer in ORCID_ISSUERS
    if user is None and (registration not in ("approval", "open") or (orcid_login and not is_orcid(subject))):
        raise SignInRefused(NOT_LINKED)
    if user is None and review:
        raise ReviewNeeded
    now = datetime.now(timezone.utc)
    registered = user is None
    try:
        if user is None:
            user = provision_user(session, first_name=(given_name or "")[:PERSON_NAME_MAX], last_name=(family_name or "")[:PERSON_NAME_MAX], email=None, username=username)
            if registration == "approval":
                user.pending_at = now
        identity = ensure_identity(session, user, issuer, subject)
    except IdentityTaken:
        raise (FirstSignInLost if registered else SignInRefused(IDENTITY_TAKEN)) from None
    if not user.first_name and given_name:
        user.first_name = given_name[:PERSON_NAME_MAX]
    if not user.last_name and family_name:
        user.last_name = family_name[:PERSON_NAME_MAX]
    sql_add_user_to_access_group(user.unique_id, user.unique_id, session, role=Role.OWNER, group_type=AccessGroupType.IDENTITY)
    identity.verified_at = identity.verified_at or now
    identity.last_used_at = now
    session.add(identity)
    session.add(user)
    if user.pending_at is not None:
        if registered:
            record_event(session, AuthEventType.REGISTERED, user=user, issuer=issuer, client_id=client_id)
        return user
    record_event(session, AuthEventType.SIGN_IN, user=user, issuer=issuer, client_id=client_id)
    return user


def record_refused_sign_in(engine, issuer: str) -> None:
    """Refusals roll back the sign-in's own transaction, so their history gets its own."""
    with Session(engine) as session, session.begin():
        record_event(session, AuthEventType.PROVIDER_REFUSED, issuer=issuer)
