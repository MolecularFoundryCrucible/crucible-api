"""A first sign-in through a provider: the person reviews their name and username before their
account exists. Until then only the sign-in record holds the verified login, and it expires with
the sign-in."""
import secrets
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.auth.common import now_or, sha256_hex
from app.auth.identity import find_identity, retry_after_concurrent_first_write
from app.auth.password_registration import RegistrationProblem, RegistrationRefused, refuse_when_list_full
from app.auth.sign_in import resolve_sign_in
from app.config import OidcProvider
from app.tables import LoginCode, LoginTransaction

USERNAME_TAKEN = "This username is already in use; choose another."


class ReviewStarted(Exception):
    """The sign-in continues on the review page: `token` names it, `secret` binds it to the browser."""

    def __init__(self, token: str, secret: str):
        super().__init__("profile review")
        self.token = token
        self.secret = secret


class ReviewGone(Exception):
    """Unknown, used or expired, or opened in another browser."""


@dataclass(frozen=True)
class Review:
    provider_key: str
    callback_uri: str
    label: str | None
    given_name: str
    family_name: str
    username: str


def begin_review(engine, transaction: LoginTransaction, provider: OidcProvider, subject: str, given_name: str | None, family_name: str | None, label: str | None, auth_time: datetime | None) -> None:
    """Keep the verified login on the sign-in record and raise ReviewStarted. Refuses with
    RegistrationRefused when the list of accounts waiting for approval is full."""
    token, secret = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with Session(engine) as session, session.begin():
        if provider.registration == "approval":
            refuse_when_list_full(session)
        row = session.exec(select(LoginTransaction).where(LoginTransaction.state_hash == transaction.state_hash).with_for_update()).one()
        row.review_token_hash = sha256_hex(token)
        row.browser_secret_hash = sha256_hex(secret)
        row.review_subject = subject
        row.review_given_name = (given_name or "")[:255]
        row.review_family_name = (family_name or "")[:255]
        row.review_label = label
        row.review_auth_time = auth_time
        session.add(row)
    raise ReviewStarted(token, secret)


def _review_row(session: Session, token: str, secret: str | None, current: datetime, *, lock: bool) -> LoginTransaction:
    if not token or not secret or len(token) > 128 or len(secret) > 128:
        raise ReviewGone
    query = select(LoginTransaction).where(LoginTransaction.review_token_hash == sha256_hex(token))
    row = session.exec(query.with_for_update() if lock else query).one_or_none()
    if row is None or row.reviewed_at is not None or current >= row.expires_at or row.review_subject is None:
        raise ReviewGone
    if row.browser_secret_hash is None or not secrets.compare_digest(row.browser_secret_hash, sha256_hex(secret)):
        raise ReviewGone
    return row


def open_review(engine, token: str, secret: str | None, *, now: datetime | None = None) -> Review:
    """What the review page shows, with a free username suggested from the provider's names."""
    from app.services.users import generate_unique_username

    with Session(engine) as session:
        row = _review_row(session, token, secret, now_or(now), lock=False)
        given, family = row.review_given_name or "", row.review_family_name or ""
        return Review(row.provider_key or "", row.callback_uri, row.review_label, given, family, generate_unique_username(session, given, family))


def checked_profile(session: Session, *, first_name: str, last_name: str, username: str) -> tuple[str, str, str]:
    """The cleaned names and username, or RegistrationRefused naming the field."""
    from app.models.users import validate_username_format
    from app.services.users import assert_profile_fields_available, assert_self_chosen_username_allowed

    first, last = first_name.strip(), last_name.strip()
    if not first or not last:
        raise RegistrationRefused(RegistrationProblem("name", "Give your first and last name."))
    try:
        cleaned = validate_username_format(username.strip())
    except ValueError as error:
        raise RegistrationRefused(RegistrationProblem("username", str(error).capitalize())) from None
    try:
        assert_self_chosen_username_allowed(cleaned, None)
    except HTTPException:
        raise RegistrationRefused(RegistrationProblem("username", "This username is reserved; choose another.")) from None
    try:
        assert_profile_fields_available(session, username=cleaned, email=None)
    except HTTPException:
        raise RegistrationRefused(RegistrationProblem("username", USERNAME_TAKEN, 409)) from None
    return first, last, cleaned


def finish_review(engine, token: str, secret: str | None, provider: OidcProvider, *, first_name: str, last_name: str, username: str, code_lifetime, now: datetime | None = None) -> tuple[LoginTransaction, str | None]:
    """Create the account and use up the sign-in in one transaction, returning the sign-in record
    and the code for the client, or None when the account waits for approval. If the login got an
    account meanwhile, it signs in to that one. Raises ReviewGone, RegistrationRefused, or
    SignInRefused."""
    current = now_or(now)
    code = secrets.token_urlsafe(48)
    result: list = []

    def write() -> None:
        result.clear()
        with Session(engine) as session, session.begin():
            row = _review_row(session, token, secret, current, lock=True)
            first, last, cleaned = first_name, last_name, None
            if find_identity(session, provider.issuer, row.review_subject) is None:
                first, last, cleaned = checked_profile(session, first_name=first_name, last_name=last_name, username=username)
                if provider.registration == "approval":
                    refuse_when_list_full(session)
            user = resolve_sign_in(session, provider.issuer, row.review_subject, first, last, registration=provider.registration, required_user=row.required_user, client_id=row.client_id, username=cleaned)
            auth_time = row.review_auth_time
            _forget(row, current)
            session.add(row)
            session.flush()
            if user.pending_at is None:
                session.add(LoginCode(
                    code_hash=sha256_hex(code), user_id=user.id, client_id=row.client_id, callback_uri=row.callback_uri,
                    code_challenge=row.code_challenge, created_at=current, expires_at=current + code_lifetime(row.client_id), auth_time=auth_time,
                ))
            session.expunge(row)
            result.append((row, code if user.pending_at is None else None))

    try:
        retry_after_concurrent_first_write(write)
    except IntegrityError:
        raise RegistrationRefused(RegistrationProblem("username", USERNAME_TAKEN, 409)) from None
    return result[0]


def cancel_review(engine, token: str, secret: str | None, *, now: datetime | None = None) -> LoginTransaction:
    """Use up the sign-in and forget the login it held, returning the record for the client's error answer."""
    current = now_or(now)
    with Session(engine) as session, session.begin():
        row = _review_row(session, token, secret, current, lock=True)
        _forget(row, current)
        session.add(row)
        session.flush()
        session.expunge(row)
    return row


def _forget(row: LoginTransaction, current: datetime) -> None:
    row.reviewed_at = current
    row.review_subject = row.review_given_name = row.review_family_name = row.review_label = None
    row.review_auth_time = None
