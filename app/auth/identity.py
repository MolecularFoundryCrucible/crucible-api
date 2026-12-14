from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import get_settings
from app.tables import LocalCredential, User, UserIdentity

T = TypeVar("T")


@dataclass(frozen=True)
class AccountLogins:
    issuers: frozenset[str]
    password: bool


def account_logins(session: Session, unique_id: str) -> AccountLogins:
    """What the named account can sign in with: its providers' issuers and whether it has a password.
    Nothing for an unknown, disabled or service account."""
    user = session.exec(select(User).where(User.unique_id == unique_id)).first()
    if user is None or user.disabled_at is not None or user.is_service_account:
        return AccountLogins(frozenset(), False)
    issuers = session.exec(select(UserIdentity.issuer).where(UserIdentity.user_id == user.id)).all()
    return AccountLogins(frozenset(issuers), session.get(LocalCredential, user.id) is not None)


class IdentityTaken(ValueError):
    pass


class FirstSignInLost(Exception):
    """A simultaneous first sign-in linked this login to the account it created."""


def retry_after_concurrent_first_write(write: Callable[[], T]) -> T:
    """Run `write`, which opens its own transaction, once more if a unique constraint stops it:
    a simultaneous first sign-in created the rows first, and the second run finds them."""
    try:
        return write()
    except (IntegrityError, FirstSignInLost):
        return write()


def default_orcid_issuer() -> str:
    settings = get_settings()
    provider = settings.auth.orcid_provider
    from app.auth.clients import sign_in_enabled

    return provider.issuer if sign_in_enabled() and provider is not None else settings.api.orcid_issuer


def find_identity(session: Session, issuer: str, subject: str) -> UserIdentity | None:
    return session.exec(select(UserIdentity).where(UserIdentity.issuer == issuer, UserIdentity.subject == subject)).one_or_none()


def ensure_identity(session: Session, user: User, issuer: str, subject: str, *, label: str | None = None, created_by: User | None = None) -> UserIdentity:
    """Link this provider account to the user in the caller's transaction, or return the existing
    link. Raises IdentityTaken if it belongs to someone else, or if the user already has a login from
    this issuer, or an ORCID."""
    if user.id is None:
        session.flush()
    existing = find_identity(session, issuer, subject)
    if existing is not None:
        if existing.user_id != user.id:
            raise IdentityTaken
        return existing
    row = UserIdentity(
        user_id=user.id,
        issuer=issuer,
        subject=subject,
        label=label,
        created_by_user_id=created_by.id if created_by is not None else None,
    )
    try:
        with session.begin_nested():
            session.add(row)
    except IntegrityError:
        existing = find_identity(session, issuer, subject)
        if existing is not None and existing.user_id == user.id:
            return existing
        raise IdentityTaken from None
    return row


class IssuerRewriteRefused(ValueError):
    pass


def rewrite_issuer(engine, old: str, new: str, *, commit: bool) -> dict[str, int]:
    """Move every login from one issuer to another, for a provider whose address changed. The new
    issuer must already be a listed provider, and nothing changes if any subject, or any person with
    one of these logins, is already linked under it. Without `commit`, only counts."""
    from sqlalchemy import update

    if old == new:
        raise IssuerRewriteRefused("The two issuers are the same")
    listed = {provider.issuer for provider in get_settings().auth.providers}
    if new not in listed:
        raise IssuerRewriteRefused(f"{new} is not the issuer of any provider in CRUCIBLE_AUTH_PROVIDERS; list it first, then rewrite")
    with Session(engine) as session, session.begin():
        subjects = session.exec(select(UserIdentity.subject).where(UserIdentity.issuer == old)).all()
        taken = session.exec(select(UserIdentity.subject).where(UserIdentity.issuer == new, UserIdentity.subject.in_(subjects))).all() if subjects else []
        if taken:
            raise IssuerRewriteRefused(f"{len(taken)} of these logins are already linked under {new}; nothing changed")
        people = select(UserIdentity.user_id).where(UserIdentity.issuer == old)
        doubled = session.exec(select(UserIdentity.id).where(UserIdentity.issuer == new, UserIdentity.user_id.in_(people))).all()
        if doubled:
            raise IssuerRewriteRefused(f"{len(doubled)} people with these logins already have one under {new}; nothing changed")
        if commit and subjects:
            session.execute(update(UserIdentity).where(UserIdentity.issuer == old).values(issuer=new).execution_options(synchronize_session=False))
        return {"logins": len(subjects)}
