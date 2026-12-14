import hashlib
import logging
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
from sqlmodel import Session, select
from fastapi import APIRouter, Depends, Form, HTTPException, Path, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.api.browser_pages import browser_headers, page
from app.auth.networks import passwords_usable, session_step_up, trusted, usable_providers
from app.auth.throttle import client_address
from app.api.dependencies import get_engine
from app.api.dependencies import get_api_root_path
from app.auth.providers import TOKEN_FAILURES, ClaimRefused, IssuerMismatch, ProviderUnavailable, authorization_url, check_response_issuer, new_code_verifier, verified_identity
from app.auth.clients import ClientUnavailable, authenticate_client, require_client_secrets
from app.auth.oauth_server import check_authorization_request
from authlib.oauth2 import OAuth2Error
from app.config import ConfigurationError, OidcProvider, get_settings
from app.tables import LoginTransaction
from app.auth.sign_in import AccountPending, record_refused_sign_in
from app.auth.login_transactions import (
    LoginRefused, SignInUnavailable, InvalidLoginRequest, check_login_request, consume_login, create_handoff_code,
    LOCAL_PROVIDER, client_redirect, create_local_code, create_login, sign_in_enabled, peek_login, error_destination, load_login_config, public_api_url, ReviewGone, review_return,
)
from app.auth.linking import LinkRefused, LinkSessionStale, answer_link_review, begin_link_review, confirm_link, identity_read, open_link, open_link_review
from app.models.identities import IdentityRead, LinkCode
from app.auth.tokens import InvalidGrant
from app.auth.password_registration import PAUSED, TRY_LATER, RegistrationRefused
from app.auth.profile_review import ReviewStarted, cancel_review, finish_review, open_review
from app.auth.sign_in import DISABLED, NOT_LINKED, SignInRefused, WRONG_USER
from app.auth.identity import AccountLogins, account_logins


callback_router = APIRouter(prefix="/oauth/callback", tags=["auth"])
link_router = APIRouter(prefix="/oauth/link", tags=["auth"])
client_security = HTTPBasic(auto_error=False)
LOGIN_COOKIE = "crucible_hub_login"


def login_cookie_name(state: str) -> str:
    """One cookie per sign-in, so parallel tabs and popups do not overwrite each other."""
    return f"{LOGIN_COOKIE}_{hashlib.sha256(state.encode()).hexdigest()[:16]}"


def _cookie_path() -> str:
    """The sign-in cookie goes only to the address the provider sends the browser back to."""
    return f"{get_api_root_path()}/oauth/callback"
_PROVIDER_ERRORS = frozenset({"access_denied", "temporarily_unavailable"})
logger = logging.getLogger(__name__)


def require_client(credentials: HTTPBasicCredentials | None = Depends(client_security)) -> str:
    """The registered client these HTTP Basic credentials name, by its client_id."""
    if not sign_in_enabled():
        raise HTTPException(status_code=503, detail="Hub authentication is unavailable")
    try:
        require_client_secrets()
        client = authenticate_client(credentials.username, credentials.password) if credentials is not None else None
    except ClientUnavailable:
        raise HTTPException(status_code=503, detail="Hub authentication is unavailable") from None
    if client is None:
        raise HTTPException(status_code=401, detail="Invalid client credentials", headers={"WWW-Authenticate": "Basic"})
    return client.client_id



def _deliver(request: Request, client_id: str, destination: str, callback_uri: str, hub_state: str, status: int = 302) -> Response:
    """Send the code back. A public client's identity cannot be verified, and a provider that
    remembers the person could finish the sign-in unseen, so the person confirms first
    (RFC 8252 8.6). The code stays in the page until they choose Allow."""
    from urllib.parse import urlsplit

    from app.auth.clients import client_by_id, code_page_url

    client = client_by_id(client_id)
    if client is None or not client.is_public:
        return browser_headers(RedirectResponse(destination, status_code=status))
    return page(request, "confirm_program.html", {
        "client_name": client.display_name,
        "where": "a code shown on this site, to copy into the application" if callback_uri == code_page_url() else urlsplit(callback_uri).netloc,
        "allow": destination, "deny": error_destination(callback_uri, hub_state, "access_denied"),
    })


def _client_error(callback_uri: str, hub_state: str, error: str) -> Response:
    return browser_headers(RedirectResponse(error_destination(callback_uri, hub_state, error), status_code=302))


def pending_page(request: Request) -> Response:
    """Shown only after a valid provider sign-in, so it reveals nothing to someone who has not proved who they are."""
    return page(request, "account_pending.html", {}, 403)


def _account_logins(engine, required_user: str | None) -> AccountLogins | None:
    """The logins of the person a client names with required_user, so only those are offered."""
    if required_user is None:
        return None
    with Session(engine) as session:
        return account_logins(session, required_user)


def _offered(address: str | None, max_age: int | None, account: AccountLogins | None) -> tuple[list[OidcProvider], bool]:
    """The providers and whether the password form are offered to this address, limited to the named account's own logins."""
    listed = [provider for provider in usable_providers(address, max_age=max_age) if account is None or provider.issuer in account.issuers]
    return listed, passwords_usable(address) and (account is None or account.password)


_AUTHORIZATION_PARAMETERS = frozenset({"response_type", "client_id", "redirect_uri", "state", "scope", "code_challenge", "code_challenge_method"})


async def start_sign_in(request: Request, engine, *, path: str, response_type: str | None, client_id: str | None, redirect_uri: str | None, state: str | None,
                        code_challenge: str | None, code_challenge_method: str | None, max_age: int | None, provider: str | None, required_user: str | None) -> Response:
    """Check an authorization request, then offer a choice of provider or send the browser to one.
    Errors go back to the client only once its redirect is verified (RFC 6749 4.1.2.1)."""
    try:
        config = await run_in_threadpool(load_login_config)
    except SignInUnavailable:
        raise HTTPException(status_code=503, detail="Hub sign-in is unavailable")
    standard = [(name, value) for name, value in request.query_params.multi_items() if name in _AUTHORIZATION_PARAMETERS and value]
    try:
        check_authorization_request(f"{config.public_api_url}{path}", standard)
    except OAuth2Error as error:
        if error.redirect_uri is None or not state:
            raise HTTPException(status_code=400, detail="Invalid sign-in request")
        return _client_error(error.redirect_uri, state, error.error)
    try:
        if code_challenge_method != "S256":
            raise InvalidLoginRequest
        check_login_request(config, client_id, redirect_uri, state, code_challenge)
    except InvalidLoginRequest:
        if not redirect_uri or not state or not 16 <= len(state) <= 256:
            raise HTTPException(status_code=400, detail="Invalid sign-in request")
        return _client_error(redirect_uri, state, "invalid_request")
    auth = get_settings().auth
    account = await run_in_threadpool(_account_logins, engine, required_user)
    listed, passwords = _offered(client_address(request), max_age, account)
    if provider == LOCAL_PROVIDER or (provider is None and (passwords or len(listed) != 1)):
        if (provider == LOCAL_PROVIDER and not passwords) or (account is None and not passwords and not listed):
            if auth.password_enabled or (provider is None and auth.providers):
                return _client_error(redirect_uri, state, "access_denied")
            raise HTTPException(status_code=400, detail="Invalid sign-in request")
        provider_state, browser_secret, _ = await run_in_threadpool(create_login, engine, config, client_id, redirect_uri, state, code_challenge, provider_key=LOCAL_PROVIDER, required_user=required_user)
        form = {"state": provider_state} | ({"max_age": max_age} if max_age is not None else {})
        response = browser_headers(RedirectResponse(f"{config.public_api_url}/oauth/sign-in?{urlencode(form)}", status_code=302))
        response.set_cookie(login_cookie_name(provider_state), browser_secret, max_age=600, path=_sign_in_path(), secure=config.public_api_url.startswith("https://"), httponly=True, samesite="lax")
        return response
    chosen = listed[0] if provider is None else next((usable for usable in listed if usable.key == provider), None)
    if chosen is None:
        if auth.provider(provider) is not None:
            return _client_error(redirect_uri, state, "access_denied")
        raise HTTPException(status_code=400, detail="Invalid sign-in request")
    try:
        code_verifier = await new_code_verifier(chosen)
        provider_state, browser_secret, nonce = await run_in_threadpool(create_login, engine, config, client_id, redirect_uri, state, code_challenge, provider_key=chosen.key, code_verifier=code_verifier, required_user=required_user)
        destination = await authorization_url(chosen, config.provider_callback_uri(chosen), provider_state, nonce, max_age, code_verifier)
    except (ProviderUnavailable, ConfigurationError, httpx.HTTPError) as error:
        logger.warning("Hub sign-in could not reach provider %s: %s", chosen.key, type(error).__name__)
        return _client_error(redirect_uri, state, "temporarily_unavailable")
    response = browser_headers(RedirectResponse(destination, status_code=302))
    response.set_cookie(
        login_cookie_name(provider_state),
        browser_secret,
        max_age=600,
        path=_cookie_path(),
        secure=config.public_api_url.startswith("https://"),
        httponly=True,
        samesite="lax",
    )
    return response


def _callback_provider(transaction: LoginTransaction, served: OidcProvider | None) -> OidcProvider:
    """The provider this callback address serves, if it is the one the sign-in started with."""
    started = get_settings().auth.provider(transaction.provider_key) if transaction.provider_key else None
    if served is None or started is None or served.key != started.key:
        raise LoginRefused("access_denied")
    return served


async def _finish_sign_in(request: Request, engine, served: OidcProvider | None, code: str | None, state: str | None, error: str | None, iss: str | None) -> Response:
    cookie = login_cookie_name(state or "")
    browser_secret = request.cookies.get(cookie)
    try:
        config = await run_in_threadpool(load_login_config)
        transaction = await run_in_threadpool(consume_login, engine, state or "", browser_secret)
    except (SignInUnavailable, InvalidLoginRequest):
        return browser_headers(PlainTextResponse("Sign-in failed. Please return to the Hub and try again.", status_code=400))
    else:
        try:
            provider = _callback_provider(transaction, served)
            await check_response_issuer(provider, iss)
            if error is not None:
                raise LoginRefused(error if error in _PROVIDER_ERRORS else "server_error")
            if code is None:
                raise LoginRefused("server_error")
            identity = await verified_identity(provider, config.provider_callback_uri(provider), code, transaction.nonce, transaction.provider_code_verifier)
            if transaction.purpose == "link":
                review = await run_in_threadpool(begin_link_review, engine, transaction, provider, identity.subject, identity.auth_time, identity.label)
                if isinstance(review, str):
                    response = browser_headers(RedirectResponse(client_redirect(transaction.callback_uri, {"code": review, "state": transaction.hub_state}), status_code=303))
                else:
                    token, secret = review
                    response = browser_headers(RedirectResponse(f"{config.public_api_url}/oauth/link/review?{urlencode({'token': token})}", status_code=303))
                    response.set_cookie(review_cookie_name(token), secret, max_age=600, path=_link_review_path(), secure=config.public_api_url.startswith("https://"), httponly=True, samesite="lax")
            else:
                auth_time = identity.auth_time
                if auth_time is None and session_step_up(provider, trusted(client_address(request))):
                    auth_time = datetime.now(timezone.utc)
                _, destination = await run_in_threadpool(lambda: create_handoff_code(engine, transaction, provider, identity.subject, identity.given_name, identity.family_name, auth_time=auth_time, label=identity.label))
                response = _deliver(request, transaction.client_id, destination, transaction.callback_uri, transaction.hub_state)
        except AccountPending:
            response = pending_page(request)
        except ReviewStarted as review:
            response = browser_headers(RedirectResponse(f"{config.public_api_url}/oauth/review-profile?{urlencode({'token': review.token})}", status_code=303))
            response.set_cookie(review_cookie_name(review.token), review.secret, max_age=600, path=_review_path(), secure=config.public_api_url.startswith("https://"), httponly=True, samesite="lax")
        except RegistrationRefused as refused:
            response = page(request, "device_done.html", {"heading": PAUSED, "message": TRY_LATER}, refused.problem.status)
        except LoginRefused as refused:
            logger.warning("Hub sign-in refused: %s", refused.reason or refused.error)
            if refused.reason in (None, WRONG_USER):
                response = _client_error(transaction.callback_uri, transaction.hub_state, refused.error)
            else:
                response = _refusal_page(request, transaction, provider, identity.label, refused.reason)
        except ClaimRefused as refused:
            logger.warning("Hub sign-in refused, the ID token does not carry the required %s", refused)
            await run_in_threadpool(record_refused_sign_in, engine, provider.issuer)
            response = _refusal_page(request, transaction, provider, None, "claims")
        except IssuerMismatch as mismatch:
            logger.warning("Hub sign-in refused, the response did not come from the expected provider: %s", mismatch)
            response = _client_error(transaction.callback_uri, transaction.hub_state, "access_denied")
        except (ProviderUnavailable, ConfigurationError, httpx.HTTPError) as failure:
            logger.warning("Hub sign-in could not reach the provider: %s", type(failure).__name__)
            response = _client_error(transaction.callback_uri, transaction.hub_state, "temporarily_unavailable")
        except TOKEN_FAILURES as failure:
            logger.warning("Hub sign-in failed: %s%s", type(failure).__name__, _provider_answer(failure, code))
            response = _client_error(transaction.callback_uri, transaction.hub_state, "server_error")
    response.delete_cookie(cookie, path=_cookie_path())
    return response


def _provider_answer(failure: Exception, code: str | None) -> str:
    """What the provider said, for the log: its OAuth error and description, with the one-time
    code removed, since some providers repeat it in the description."""
    error = getattr(failure, "error", None)
    if not isinstance(error, str) or not error:
        return ""
    description = getattr(failure, "description", None)
    if not isinstance(description, str) or not description:
        return f" ({error})"
    if code:
        description = description.replace(code, "[code]")
    return f" ({error}: {description[:200]})"


_CALLBACK_RESPONSES = {302: {"description": "Redirect to the Hub with a sign-in code, or with state and an RFC 6749 error"}, 400: {"description": "The sign-in cannot be matched to this browser, so nothing is trusted enough to redirect to"}}


@callback_router.get("/{key}", response_class=RedirectResponse, status_code=302, responses=_CALLBACK_RESPONSES)
async def finish_provider_login(
    request: Request,
    key: str = Path(max_length=32),
    code: str | None = Query(default=None, max_length=2048),
    state: str | None = Query(default=None, max_length=128),
    error: str | None = Query(default=None, max_length=256),
    iss: str | None = Query(default=None, max_length=512),
    engine=Depends(get_engine),
) -> Response:
    """Where a provider sends the browser back after sign-in: register `<API address>/oauth/callback/{key}` with the provider."""
    return await _finish_sign_in(request, engine, get_settings().auth.provider(key), code, state, error, iss)


@link_router.get("/start", response_class=RedirectResponse, status_code=302, responses={302: {"description": "Redirect to the provider, which asks the person to sign in again, or to the Hub with an error"}, 400: {"description": "Unknown, used or expired start address"}})
async def link_start(request: Request, token: str = Query(min_length=1, max_length=128), engine=Depends(get_engine)) -> Response:
    """Continue a link the Hub started: opened once, by the person's browser."""
    try:
        config = await run_in_threadpool(load_login_config)
        transaction, provider_state, browser_secret = await run_in_threadpool(open_link, engine, token)
    except (SignInUnavailable, InvalidLoginRequest):
        return browser_headers(PlainTextResponse("This link address is not valid any more. Return to the Hub and start again.", status_code=400))
    provider = get_settings().auth.provider(transaction.provider_key)
    if provider is None:
        return _client_error(transaction.callback_uri, transaction.hub_state, "access_denied")
    try:
        destination = await authorization_url(provider, config.provider_callback_uri(provider), provider_state, transaction.nonce, 0, transaction.provider_code_verifier)
    except (ProviderUnavailable, ConfigurationError, httpx.HTTPError) as error:
        logger.warning("Linking could not reach provider %s: %s", provider.key, type(error).__name__)
        return _client_error(transaction.callback_uri, transaction.hub_state, "temporarily_unavailable")
    response = browser_headers(RedirectResponse(destination, status_code=302))
    response.set_cookie(login_cookie_name(provider_state), browser_secret, max_age=600, path=_cookie_path(), secure=config.public_api_url.startswith("https://"), httponly=True, samesite="lax")
    return response


_LINK_CODE_RESPONSES = {401: {"description": "Invalid client, link code or session, or `insufficient_user_authentication` when the session that started the link has no sign-in within 10 minutes"}, 503: {"description": "Hub sign-in unavailable"}}


@link_router.post("/confirm", response_model=IdentityRead, responses={**_LINK_CODE_RESPONSES, 201: {"description": "The login was added"}, 409: {"description": "The status that refuses the link: `linked_to_another_account`, `provider_already_linked`"}})
def link_confirm(body: LinkCode, response: Response, client_id: str = Depends(require_client), engine=Depends(get_engine)) -> IdentityRead:
    """Add the login to the account of the person who started the link and is confirming it now:
    201 when it is added, 200 when it was already on the account and is now verified."""
    try:
        identity, added = confirm_link(engine, body.code, body.code_verifier, client_id, body.redirect_uri, body.session_token)
    except LinkSessionStale:
        raise HTTPException(status_code=401, detail={"code": "insufficient_user_authentication", "message": "The session confirming this link needs a sign-in within the last 10 minutes"})
    except InvalidGrant:
        raise HTTPException(status_code=401, detail="Invalid or expired link code")
    except LinkRefused as refused:
        raise HTTPException(status_code=409, detail={"code": refused.reason, "message": "This login cannot be added to the account"})
    response.status_code = 201 if added else 200
    response.headers["Cache-Control"] = "no-store"
    return identity_read(identity)


password_router = APIRouter(prefix="/oauth", tags=["auth"])
DEVICE_COOKIE = "crucible_device"
SIGN_IN_FAILED = "Sign-in failed. Check your details, or try again in a few minutes."


def _sign_in_path() -> str:
    return f"{get_api_root_path()}/oauth/sign-in"


def _origin(uri: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.netloc}"


def _client_request(transaction: LoginTransaction, max_age: int | None) -> dict:
    """The client's own authorization request, to restart this sign-in with."""
    return {
        "response_type": "code", "client_id": transaction.client_id, "redirect_uri": transaction.callback_uri, "state": transaction.hub_state,
        "code_challenge": transaction.code_challenge, "code_challenge_method": "S256",
    } | ({"max_age": max_age} if max_age is not None else {}) | ({"required_user": transaction.required_user} if transaction.required_user else {})


def _refusal_page(request: Request, transaction: LoginTransaction, provider: OidcProvider, label: str | None, reason: str) -> Response:
    """Why a provider sign-in did not let the person in. Shown only after the provider proved who
    they are. A recent sign-in for a named person (required_user) is not restarted here, since the
    restart would drop its max_age."""
    from app.auth.password_registration import registration_open

    again = None if transaction.required_user or reason == DISABLED else f"{public_api_url()}/oauth/authorize?{urlencode(_client_request(transaction, None))}"
    return page(request, "sign_in_refused.html", {
        "reason": reason, "again": again, "cancel": error_destination(transaction.callback_uri, transaction.hub_state, "access_denied"),
        "register": f"{public_api_url()}/oauth/register" if reason == NOT_LINKED and registration_open() and passwords_usable(client_address(request)) else None,
        "login": {"provider_name": provider.display_name, "is_orcid": provider.is_orcid, "logo_uri": provider.logo_uri, "label": label},
    }, 403)


def _sign_in_page(request: Request, engine, *, state: str = "", username: str = "", problem: str | None = None, expired: bool = False, transaction: LoginTransaction | None = None, max_age: int | None = None, status: int = 200) -> Response:
    """The one sign-in page: the password form where passwords can be used, and the providers, each
    restarting this sign-in at the authorization endpoint with the client's own request. For a named
    person, only their own logins. The form posts to itself, then the answer redirects to the client,
    so form-action names both."""
    from app.auth.password_registration import registration_open

    if transaction is None:
        return page(request, "sign_in.html", {"expired": True}, status, scripts=True)
    account = _account_logins(engine, transaction.required_user)
    listed, form = _offered(client_address(request), max_age, account)
    restart = _client_request(transaction, max_age)
    methods = [
        {"display_name": provider.display_name, "is_orcid": provider.is_orcid, "logo_uri": provider.logo_uri, "href": f"{public_api_url()}/oauth/authorize?{urlencode({**restart, 'provider': provider.key})}"}
        for provider in listed
    ]
    targets = f"'self' {_origin(transaction.callback_uri)}"
    return page(request, "sign_in.html", {
        "state": state, "username": username, "problem": problem, "form": form, "methods": methods, "max_age": max_age,
        "can_register": transaction.required_user is None and registration_open() and passwords_usable(client_address(request)),
        "cancel": error_destination(transaction.callback_uri, transaction.hub_state, "access_denied"),
    }, status if form or methods else 403, form_action=targets, scripts=True)


def _password_holder(engine, username: str) -> tuple[int, str, bool] | None:
    """The account a username names, if it may sign in with a password: its id, unique_id and
    whether it waits for approval. Usernames match regardless of case and surrounding spaces."""
    from sqlalchemy import func

    from app.tables import User

    wanted = username.strip().lower()
    if not wanted:
        return None
    with Session(engine) as session:
        user = session.exec(select(User).where(func.lower(User.username) == wanted)).first()
    if user is None or user.is_service_account or user.disabled_at is not None:
        return None
    return user.id, user.unique_id, user.pending_at is not None


def _require_passwords() -> None:
    if not get_settings().auth.password_enabled:
        raise HTTPException(status_code=404, detail="Not found")


def _not_on_this_network(request: Request) -> Response | None:
    """The page for a password sign-in from outside the trusted networks, before any password is checked."""
    if passwords_usable(client_address(request)):
        return None
    logger.warning("password_sign_in_refused reason=untrusted_network")
    return page(request, "device_done.html", {"heading": "Passwords cannot be used here", "message": "Password sign-in works only from this organization's trusted networks. Sign in another way, or connect to a trusted network first."}, 403)


@password_router.get("/sign-in", response_class=HTMLResponse, responses={400: {"description": "Unknown, used or expired sign-in", "content": {"text/html": {}}}, 403: {"description": "None of the named person's logins can be used here", "content": {"text/html": {}}}})
def sign_in_page(request: Request, state: str = Query(min_length=1, max_length=128), max_age: int | None = Query(default=None, ge=0, le=86400), engine=Depends(get_engine)) -> Response:
    """The sign-in page for a sign-in started at /oauth/authorize."""
    try:
        transaction = peek_login(engine, state, request.cookies.get(login_cookie_name(state)))
    except InvalidLoginRequest:
        return _sign_in_page(request, engine, expired=True, status=400)
    return _sign_in_page(request, engine, state=state, transaction=transaction, max_age=max_age)


@password_router.post("/sign-in", response_class=RedirectResponse, status_code=303, responses={
    303: {"description": "Back to the client with code, state and iss"}, 400: {"description": "Unknown, used or expired sign-in", "content": {"text/html": {}}},
    401: {"description": "Sign-in failed; the same answer for every reason", "content": {"text/html": {}}}, 403: {"description": "The account waits for approval, or passwords cannot be used from this network", "content": {"text/html": {}}}, 404: {"description": "Passwords are off"},
})
async def password_sign_in(
    request: Request,
    username: str = Form(max_length=255),
    password: str = Form(max_length=1024),
    state: str = Form(min_length=1, max_length=128),
    max_age: int | None = Form(default=None, ge=0, le=86400),
    engine=Depends(get_engine),
) -> Response:
    """Check a password within the attempt limits. Every failure, for whatever reason, gives the same
    page, status and time. A typo keeps the sign-in; only a success uses it up."""
    from app.auth.throttle import HashBusy, attempt_password, issue_device_cookie, read_device_cookie

    _require_passwords()
    if (refused := _not_on_this_network(request)) is not None:
        return refused
    browser_secret = request.cookies.get(login_cookie_name(state))
    try:
        transaction = await run_in_threadpool(peek_login, engine, state, browser_secret)
    except InvalidLoginRequest:
        return await run_in_threadpool(lambda: _sign_in_page(request, engine, expired=True, status=400))
    holder = await run_in_threadpool(_password_holder, engine, username)
    user_id = holder[0] if holder else None
    device = await run_in_threadpool(read_device_cookie, request.cookies.get(DEVICE_COOKIE), user_id) if user_id is not None else None
    try:
        valid = await run_in_threadpool(attempt_password, engine, user_id, password, client_address(request), device_cookie=device)
    except HashBusy:
        valid = False
    if not valid:
        return await run_in_threadpool(lambda: _sign_in_page(request, engine, state=state, username=username.strip(), problem=SIGN_IN_FAILED, transaction=transaction, max_age=max_age, status=401))
    _, unique_id, pending = holder
    if pending:
        await run_in_threadpool(consume_login, engine, state, browser_secret)
        return pending_page(request)
    if transaction.required_user is not None and transaction.required_user != unique_id:
        await run_in_threadpool(consume_login, engine, state, browser_secret)
        response = browser_headers(RedirectResponse(error_destination(transaction.callback_uri, transaction.hub_state, "login_required"), status_code=303))
    else:
        try:
            destination = await run_in_threadpool(create_local_code, engine, state, browser_secret, user_id)
        except InvalidLoginRequest:
            return await run_in_threadpool(lambda: _sign_in_page(request, engine, expired=True, status=400))
        response = _deliver(request, transaction.client_id, destination, transaction.callback_uri, transaction.hub_state, status=303)
    secure = request.url.scheme == "https" or public_api_url().startswith("https://")
    changed = await run_in_threadpool(_password_changed_at, engine, user_id)
    device_cookie = await run_in_threadpool(issue_device_cookie, user_id, changed)
    response.set_cookie(DEVICE_COOKIE, device_cookie, max_age=get_settings().auth.device_cookie_days * 86400, path=_sign_in_path(), secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(login_cookie_name(state), path=_sign_in_path())
    return response


def _password_changed_at(engine, user_id: int):
    from app.tables import LocalCredential

    with Session(engine) as session:
        return session.get(LocalCredential, user_id).password_changed_at


REVIEW_COOKIE = "crucible_review"


def review_cookie_name(token: str) -> str:
    return f"{REVIEW_COOKIE}_{hashlib.sha256(token.encode()).hexdigest()[:16]}"


def _review_path() -> str:
    return f"{get_api_root_path()}/oauth/review-profile"


def _review_page(request: Request, review, *, token: str, first_name: str, last_name: str, username: str, problem: str | None = None, status: int = 200) -> Response:
    """The form posts to itself, then the answer redirects to the client, so form-action names both."""
    provider = get_settings().auth.provider(review.provider_key)
    login = {"provider_name": provider.display_name if provider else review.provider_key, "is_orcid": bool(provider and provider.is_orcid), "logo_uri": provider and provider.logo_uri, "label": review.label}
    return page(request, "review_profile.html", {
        "token": token, "login": login, "first_name": first_name, "last_name": last_name, "username": username, "problem": problem,
        "approval": bool(provider and provider.registration == "approval"),
    }, status, form_action=f"'self' {_origin(review.callback_uri)}")


def _review_gone(request: Request, sign_in: str | None) -> Response:
    return page(request, "review_profile.html", {"expired": True, "sign_in": sign_in}, 400)


@password_router.get("/review-profile", response_class=HTMLResponse, responses={400: {"description": "Unknown, used or expired sign-up, or another browser", "content": {"text/html": {}}}})
def review_profile_form(request: Request, token: str = Query(min_length=1, max_length=128), engine=Depends(get_engine)) -> Response:
    """After a first sign-in through a provider: the name and username of the account to create."""
    try:
        review = open_review(engine, token, request.cookies.get(review_cookie_name(token)))
    except ReviewGone:
        return _review_gone(request, review_return(engine, token))
    return _review_page(request, review, token=token, first_name=review.given_name, last_name=review.family_name, username=review.username)


@password_router.post("/review-profile", response_class=RedirectResponse, status_code=303, responses={
    303: {"description": "Back to the client with code, state and iss, or with error=access_denied after Cancel"},
    400: {"description": "Unknown, used or expired sign-up, or another browser", "content": {"text/html": {}}},
    403: {"description": "The account was created and waits for approval", "content": {"text/html": {}}},
    409: {"description": "The username is taken", "content": {"text/html": {}}}, 422: {"description": "A field is not valid", "content": {"text/html": {}}},
    503: {"description": "Account requests are paused", "content": {"text/html": {}}},
})
async def review_profile_submit(
    request: Request,
    token: str = Form(min_length=1, max_length=128),
    decision: str = Form(pattern="^(create|cancel)$"),
    first_name: str = Form(default="", max_length=100),
    last_name: str = Form(default="", max_length=100),
    username: str = Form(default="", max_length=64),
    engine=Depends(get_engine),
) -> Response:
    """Create the account and finish the sign-in, or cancel it. Nothing exists until Create."""
    from app.auth.login_transactions import code_lifetime

    secret = request.cookies.get(review_cookie_name(token))
    try:
        review = await run_in_threadpool(open_review, engine, token, secret)
        if decision == "cancel":
            row = await run_in_threadpool(cancel_review, engine, token, secret)
            response = browser_headers(RedirectResponse(error_destination(row.callback_uri, row.hub_state, "access_denied"), status_code=303))
            response.delete_cookie(review_cookie_name(token), path=_review_path())
            return response
        provider = get_settings().auth.provider(review.provider_key)
        if provider is None:
            row = await run_in_threadpool(cancel_review, engine, token, secret)
            return browser_headers(RedirectResponse(error_destination(row.callback_uri, row.hub_state, "access_denied"), status_code=303))
        row, code = await run_in_threadpool(lambda: finish_review(engine, token, secret, provider, first_name=first_name, last_name=last_name, username=username, code_lifetime=code_lifetime))
    except ReviewGone:
        return _review_gone(request, await run_in_threadpool(review_return, engine, token))
    except RegistrationRefused as refused:
        return _review_page(request, review, token=token, first_name=first_name, last_name=last_name, username=username, problem=refused.problem.message, status=refused.problem.status)
    except SignInRefused as refused:
        await run_in_threadpool(record_refused_sign_in, engine, provider.issuer)
        row = await run_in_threadpool(cancel_review, engine, token, secret)
        return browser_headers(RedirectResponse(error_destination(row.callback_uri, row.hub_state, "login_required" if refused.reason == WRONG_USER else "access_denied"), status_code=303))
    if code is None:
        response = pending_page(request)
    else:
        response = _deliver(request, row.client_id, client_redirect(row.callback_uri, {"code": code, "state": row.hub_state}), row.callback_uri, row.hub_state, status=303)
    response.delete_cookie(review_cookie_name(token), path=_review_path())
    return response


LINK_REFUSALS = {
    "provider_already_linked": "Your account already has a login from this provider. Remove it before adding a different one.",
    "linked_to_another_account": "This login already belongs to another Crucible account, so it can't be added to yours. If both accounts are yours, ask an administrator.",
}


def _link_gone(request: Request, account: str | None) -> Response:
    return page(request, "link_confirm.html", {"expired": True, "account": account}, 400)


def _link_review_path() -> str:
    return f"{get_api_root_path()}/oauth/link/review"


@link_router.get("/review", response_class=HTMLResponse, responses={400: {"description": "Unknown, used or expired link, or another browser", "content": {"text/html": {}}}})
def link_review_page(request: Request, token: str = Query(min_length=1, max_length=128), engine=Depends(get_engine)) -> Response:
    """After the provider: the login, the account it would join, and Add or Cancel."""
    try:
        review = open_link_review(engine, token, request.cookies.get(review_cookie_name(token)))
    except ReviewGone:
        return _link_gone(request, review_return(engine, token))
    provider = get_settings().auth.provider(review.provider_key)
    return page(request, "link_confirm.html", {
        "token": token, "status": review.status, "refusal": LINK_REFUSALS.get(review.status), "person": review.person, "username": review.username,
        "login": {"provider_name": provider.display_name, "is_orcid": provider.is_orcid, "logo_uri": provider.logo_uri, "label": review.label},
    }, form_action=f"'self' {_origin(review.callback_uri)}")


@link_router.post("/review", response_class=RedirectResponse, status_code=303, responses={
    303: {"description": "Back to the Hub's link callback with code and state after Add, or with error and state: access_denied after Cancel, or the refusing status"},
    400: {"description": "Unknown, used or expired link, or another browser", "content": {"text/html": {}}},
})
def link_review_answer(request: Request, token: str = Form(min_length=1, max_length=128), decision: str = Form(pattern="^(add|cancel)$"), engine=Depends(get_engine)) -> Response:
    """The person's answer. Add gives the Hub a code, which it confirms with the session that started the link."""
    try:
        row, code, error = answer_link_review(engine, token, request.cookies.get(review_cookie_name(token)), add=decision == "add")
    except ReviewGone:
        return _link_gone(request, review_return(engine, token))
    destination = client_redirect(row.callback_uri, {"code": code, "state": row.hub_state}) if code else error_destination(row.callback_uri, row.hub_state, error)
    response = browser_headers(RedirectResponse(destination, status_code=303))
    response.delete_cookie(review_cookie_name(token), path=_link_review_path())
    return response
