import base64
import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import FastAPI
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey
from sqlmodel import Session, select

from app.api.dependencies import get_engine
from app.api.routes import auth as auth_routes
from app.api.routes import oauth as oauth_routes
from app.api.routes import browser_sign_in as routes
from app.config import get_settings, missing_required_settings
from app.tables import AuthEvent, LoginCode, LoginTransaction, User, UserIdentity
from app.utils.general import is_valid_mfid
from tests.auth.test_auth_providers import LAB_ENTRY, ORCID_ENTRY, FakeProvider

HUB_CALLBACK = "https://hub.example/hub/auth/callback"
API_URL = "http://localhost:7777"
ORCID = "0000-0002-1825-0097"
LAB_ISSUER = LAB_ENTRY["issuer"]
LOGIN = {
    "client_id": "crucible-hub",
    "redirect_uri": HUB_CALLBACK,
    "state": "hub-state-123456789",
    "code_challenge": "a" * 43,
    "code_challenge_method": "S256", "response_type": "code",
}


@pytest.fixture
def remote(monkeypatch):
    fakes = {"orcid.org": FakeProvider(), "login.example.org": FakeProvider(LAB_ISSUER, "crucible")}

    async def handle(self, request):
        await request.aread()
        return fakes[request.url.host].respond(request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handle)
    return fakes


@pytest.fixture
def configure(monkeypatch):
    def apply(*entries):
        monkeypatch.setenv("CRUCIBLE_AUTH_PROVIDERS", json.dumps(list(entries)))
        get_settings.cache_clear()
    monkeypatch.setenv("HUB_AUTH_ENABLED", "true")
    monkeypatch.setenv("HUB_AUTH_CLIENT_ID", "crucible-hub")
    monkeypatch.setenv("HUB_AUTH_CLIENT_SECRET", "hub-secret-padded-to-at-least-32-chars00")
    monkeypatch.setenv("HUB_AUTH_CALLBACK_URI", HUB_CALLBACK)
    monkeypatch.setenv("HUB_AUTH_PUBLIC_API_URL", API_URL)
    monkeypatch.setenv("OIDC_ORCID_CLIENT_SECRET", "orcid-secret")
    monkeypatch.setenv("OIDC_LAB_CLIENT_SECRET", "lab-secret")
    monkeypatch.setattr(routes, "get_api_root_path", lambda: "")
    apply(ORCID_ENTRY, LAB_ENTRY)
    return apply


@pytest.fixture
def client(db_engine, configure, remote):
    app = FastAPI()
    app.include_router(oauth_routes.router)
    app.include_router(routes.callback_router)
    app.include_router(routes.password_router)
    app.include_router(auth_routes.router)
    app.dependency_overrides[get_engine] = lambda: db_engine
    with TestClient(app, base_url=API_URL) as test_client:
        yield test_client


def start(client, remote, key=None, **extra):
    params = {**LOGIN, **extra, **({"provider": key} if key else {})}
    started = client.get("/oauth/authorize", params=params, follow_redirects=False)
    assert started.status_code == 302, started.text
    query = parse_qs(urlparse(started.headers["location"]).query)
    return query


def finish(client, path, query, code="provider-code"):
    return client.get(path, params={"code": code, "state": query["state"][0]}, follow_redirects=False)


def sign_in(client, remote, host, key, path, subject, **extra):
    query = start(client, remote, key, **extra)
    remote[host].claims = {"nonce": query["nonce"][0], "sub": subject}
    return finish(client, path, query)


def lab_sign_in(client, remote, subject="lab-user", **extra):
    return sign_in(client, remote, "login.example.org", "lab", "/oauth/callback/lab", subject, **extra)


def orcid_sign_in(client, remote, subject=ORCID, **extra):
    return sign_in(client, remote, "orcid.org", "orcid", "/oauth/callback/orcid", subject, **extra)


def link(db_engine, issuer, subject, unique_id="0tmnyhfztdwc1000w2kspzsnh0", **fields):
    with Session(db_engine) as session, session.begin():
        user = User(unique_id=unique_id, first_name="Ada", last_name="Lovelace", **fields)
        session.add(user)
        session.flush()
        session.add(UserIdentity(user_id=user.id, issuer=issuer, subject=subject))
    return unique_id


def hub_answer(response):
    assert response.status_code in (302, 303), response.text
    assert response.headers["location"].startswith(HUB_CALLBACK + "?")
    answer = {name: values[0] for name, values in parse_qs(urlparse(response.headers["location"]).query).items()}
    assert answer.pop("iss") == API_URL
    return answer


def refused(response, title):
    assert response.status_code == 403, response.text
    assert f"<h1>{title}</h1>" in response.text, response.text
    return response.text


def review_address(response):
    assert response.status_code == 303, response.text
    location = urlparse(response.headers["location"])
    assert location.path == "/oauth/review-profile"
    return parse_qs(location.query)["token"][0]


def create_after_review(client, response, **fields):
    token = review_address(response)
    form = {"token": token, "decision": "create", "first_name": "Ada", "last_name": "Lovelace", "username": "ada", **fields}
    return client.post("/oauth/review-profile", data=form, follow_redirects=False)


def issued_codes(db_engine):
    with Session(db_engine) as session:
        return session.exec(select(LoginCode)).all()


def people(db_engine):
    with Session(db_engine) as session:
        return session.exec(select(User.unique_id)).all()


def test_methods_lists_each_provider_without_its_settings(client):
    assert client.get("/auth/methods").json() == [
        {"key": "orcid", "display_name": "ORCID", "kind": "oidc", "is_orcid": True, "logo_uri": None, "registration_url": None},
        {"key": "lab", "display_name": "Example Lab", "kind": "oidc", "is_orcid": False, "logo_uri": None, "registration_url": None},
    ]


def test_providers_limited_to_trusted_networks_are_offered_only_inside_them(client, configure, monkeypatch):
    monkeypatch.setenv("CRUCIBLE_AUTH_TRUSTED_NETWORKS", "10.0.0.0/8")
    configure(ORCID_ENTRY, LAB_ENTRY | {"networks": "trusted"})
    inside, outside = (TestClient(client.app, base_url=API_URL, client=(address, 50000)) for address in ("10.1.2.3", "192.0.2.1"))
    assert [method["key"] for method in inside.get("/auth/methods").json()] == ["orcid", "lab"]
    assert [method["key"] for method in outside.get("/auth/methods").json()] == ["orcid"]
    denied = outside.get("/oauth/authorize", params=LOGIN | {"provider": "lab"}, follow_redirects=False)
    assert parse_qs(urlparse(denied.headers["location"]).query)["error"] == ["access_denied"]


def test_a_provider_session_counts_as_recent_only_where_session_step_up_allows(client, remote, configure, monkeypatch, db_engine):
    monkeypatch.setenv("CRUCIBLE_AUTH_TRUSTED_NETWORKS", "10.0.0.0/8")
    configure(ORCID_ENTRY, LAB_ENTRY | {"max_age_supported": False, "session_step_up": "trusted"})
    inside, outside = (TestClient(client.app, base_url=API_URL, client=(address, 50000)) for address in ("10.1.2.3", "192.0.2.1"))
    denied = outside.get("/oauth/authorize", params=LOGIN | {"provider": "lab", "max_age": "0"}, follow_redirects=False)
    assert parse_qs(urlparse(denied.headers["location"]).query)["error"] == ["access_denied"]
    link(db_engine, LAB_ISSUER, "lab-user")
    query = start(inside, remote, "lab", max_age="0")
    assert query["prompt"] == ["select_account"]
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    assert "code" in hub_answer(finish(inside, "/oauth/callback/lab", query))
    assert issued_codes(db_engine)[0].auth_time is not None


def test_methods_is_empty_without_the_hub(client, monkeypatch):
    monkeypatch.setenv("HUB_AUTH_ENABLED", "false")
    get_settings.cache_clear()
    assert client.get("/auth/methods").json() == []


def test_one_method_redirects_directly(client, remote, configure):
    configure(ORCID_ENTRY)
    assert start(client, remote)["client_id"] == ["APP-TEST"]


def sign_in_page(client, **extra):
    started = client.get("/oauth/authorize", params={**LOGIN, **extra}, follow_redirects=False)
    assert started.status_code == 302 and urlparse(started.headers["location"]).path == "/oauth/sign-in", started.text
    return client.get(started.headers["location"])


def test_several_methods_go_to_the_sign_in_page(client):
    page = sign_in_page(client)
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "Sign in with ORCID" in page.text and "Sign in with Example Lab" in page.text


def test_sign_in_page_cannot_be_framed_cached_or_leak_its_address(client):
    page = sign_in_page(client)
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert page.headers["x-content-type-options"] == "nosniff"


def test_sign_in_page_uses_no_blocked_markup(client):
    text = sign_in_page(client).text.lower()
    for blocked in ("style=", " src=", "<image", "<use", "<link", "url(", "@import", "@font-face", " on"):
        assert blocked not in re.sub(r'href="[^"]+"', "", text.replace("<a href", "<a-href")), blocked


def test_sign_in_page_shows_each_providers_logo_the_orcid_mark_or_an_initial(client, configure):
    page = sign_in_page(client).text
    assert page.count('class="logo"') == 1
    assert page.index('class="provider-mark"') < page.index("Sign in with ORCID") < page.index('class="initial" aria-hidden="true">E<') < page.index("Sign in with Example Lab")
    logo = "data:image/svg+xml;base64,PHN2Zy8+"
    configure({**LAB_ENTRY, "key": "one", "logo_uri": logo}, {**LAB_ENTRY, "key": "two", "issuer": "https://other.example.org"})
    answer = sign_in_page(client)
    assert f'<img class="provider-mark" src="{logo}" alt="">' in answer.text and "img-src data:;" in answer.headers["content-security-policy"]
    assert client.get("/auth/methods").json()[0]["logo_uri"] == logo


def test_a_provider_can_show_a_shipped_mark(client, configure):
    configure(ORCID_ENTRY, {**LAB_ENTRY, "icon": "berkeley-lab"})
    page = sign_in_page(client).text
    assert page.count('<svg xmlns="http://www.w3.org/2000/svg" class="provider-mark" viewBox="0 0 140 140"') == 1 and 'class="initial"' not in page
    assert client.get("/auth/methods").json()[1]["logo_uri"].startswith("data:image/svg+xml;base64,")


def test_sign_in_page_links_carry_only_known_parameters(client):
    page = sign_in_page(client, injected="value", next="https://evil.example")
    assert "injected" not in page.text and "evil.example" not in page.text


def test_sign_in_page_escapes_what_the_request_carries(client):
    hostile = '"><script>alert(1)</script>aaaaaaaa'
    page = sign_in_page(client, state=hostile)
    assert page.status_code == 200 and "<script>alert" not in page.text
    assert [link["state"] for link in sign_in_links(client, state=hostile)] == [[hostile], [hostile]]


def test_sign_in_page_escapes_display_name(client, configure):
    configure(ORCID_ENTRY, {**LAB_ENTRY, "display_name": '<script>alert("x")</script>'})
    page = sign_in_page(client)
    assert "<script>alert" not in page.text
    assert "&lt;script&gt;" in page.text


def sign_in_links(client, **extra):
    page = sign_in_page(client, **extra)
    return [parse_qs(urlparse(unescape(link)).query) for link in re.findall(r'href="([^"]*/oauth/authorize\?[^"]+)"', page.text)]


def account(db_engine, *logins, unique_id="0tmnyhfztdwc1000w2kspzsnh0"):
    with Session(db_engine) as session, session.begin():
        user = User(unique_id=unique_id, first_name="Ada", last_name="Lovelace")
        session.add(user)
        session.flush()
        session.add_all(UserIdentity(user_id=user.id, issuer=issuer, subject=subject) for issuer, subject in logins)
    return unique_id


def test_sign_in_page_links_keep_the_hubs_request(client, db_engine):
    unique_id = account(db_engine, ("https://orcid.org", ORCID), (LAB_ISSUER, "lab-user"))
    links = sign_in_links(client, max_age="0", required_user=unique_id)
    assert [link["provider"] for link in links] == [["orcid"], ["lab"]]
    for link in links:
        assert link["state"] == [LOGIN["state"]]
        assert link["code_challenge"] == [LOGIN["code_challenge"]]
        assert link["max_age"] == ["0"]
        assert link["required_user"] == [unique_id]


def test_a_named_person_is_offered_only_their_own_logins(client, db_engine):
    unique_id = account(db_engine, (LAB_ISSUER, "lab-user"))
    started = client.get("/oauth/authorize", params={**LOGIN, "required_user": unique_id}, follow_redirects=False)
    assert urlparse(started.headers["location"]).hostname == "login.example.org"
    other = client.get("/oauth/authorize", params={**LOGIN, "required_user": unique_id, "provider": "orcid"}, follow_redirects=False)
    assert parse_qs(urlparse(other.headers["location"]).query)["error"] == ["access_denied"]


def test_each_method_gets_its_own_state(client, remote):
    orcid = start(client, remote, "orcid")
    lab = start(client, remote, "lab")
    assert orcid["state"] != lab["state"]
    assert orcid["nonce"] != lab["nonce"]


def test_max_age_zero_forces_fresh_sign_in_for_each_method(client, remote):
    for key in ("orcid", "lab"):
        query = start(client, remote, key, max_age="0")
        assert query["max_age"] == ["0"] and query["prompt"] == ["login"]


def test_a_provider_sends_its_authorization_params_unless_a_fresh_sign_in_needs_the_prompt(client, remote, configure):
    configure(ORCID_ENTRY, {**LAB_ENTRY, "authorization_params": {"prompt": "select_account", "hd": "lab.example"}})
    query = start(client, remote, "lab")
    assert (query["prompt"], query["hd"]) == (["select_account"], ["lab.example"])
    assert start(client, remote, "lab", max_age="0")["prompt"] == ["login"]


def test_a_provider_without_max_age_is_not_offered_for_a_recent_sign_in(client, configure):
    configure(ORCID_ENTRY, {**LAB_ENTRY, "max_age_supported": False})
    fresh = client.get("/oauth/authorize", params={**LOGIN, "max_age": "0"}, follow_redirects=False)
    assert urlparse(fresh.headers["location"]).hostname == "orcid.org"
    denied = client.get("/oauth/authorize", params={**LOGIN, "max_age": "0", "provider": "lab"}, follow_redirects=False)
    assert parse_qs(urlparse(denied.headers["location"]).query)["error"] == ["access_denied"]
    assert [link["provider"] for link in sign_in_links(client)] == [["orcid"], ["lab"]]


def test_unknown_provider_is_refused(client):
    assert client.get("/oauth/authorize", params={**LOGIN, "provider": "nope"}, follow_redirects=False).status_code == 400


def test_each_provider_gets_its_own_callback_address(client, remote):
    assert start(client, remote, "orcid")["redirect_uri"] == [f"{API_URL}/oauth/callback/orcid"]
    assert start(client, remote, "lab")["redirect_uri"] == [f"{API_URL}/oauth/callback/lab"]


def test_callback_for_other_provider_refused(client, remote, db_engine):
    query = start(client, remote, "orcid")
    remote["login.example.org"].claims = {"nonce": query["nonce"][0]}
    assert hub_answer(finish(client, "/oauth/callback/lab", query))["error"] == "access_denied"
    assert remote["login.example.org"].token_requests == []
    assert remote["orcid.org"].token_requests == []
    assert issued_codes(db_engine) == []


def test_callback_for_unknown_provider_refused(client, remote):
    query = start(client, remote, "lab")
    assert hub_answer(finish(client, "/oauth/callback/nope", query))["error"] == "access_denied"


def test_state_from_other_browser_refused(client, remote):
    query = start(client, remote, "lab")
    client.cookies.clear()
    refused = finish(client, "/oauth/callback/lab", query)
    assert refused.status_code == 400
    assert "location" not in refused.headers
    assert remote["login.example.org"].token_requests == []


def test_pkce_sent_when_advertised(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user")
    remote["login.example.org"].metadata["code_challenge_methods_supported"] = ["plain", "S256"]
    query = start(client, remote, "lab")
    assert query["code_challenge_method"] == ["S256"]
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    assert "code" in hub_answer(finish(client, "/oauth/callback/lab", query))
    form = parse_qs(remote["login.example.org"].token_requests[0].content.decode())
    assert create_s256_code_challenge(form["code_verifier"][0]) == query["code_challenge"][0]


@pytest.mark.parametrize("advertised", [None, ["plain"], "S256"])
def test_pkce_omitted_unless_s256_is_advertised(client, remote, db_engine, advertised):
    link(db_engine, LAB_ISSUER, "lab-user")
    if advertised is not None:
        remote["login.example.org"].metadata["code_challenge_methods_supported"] = advertised
    query = start(client, remote, "lab")
    assert "code_challenge" not in query
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    finish(client, "/oauth/callback/lab", query)
    assert "code_verifier" not in parse_qs(remote["login.example.org"].token_requests[0].content.decode())


def test_orcid_sign_in_creates_an_account_with_an_mfid_after_the_review(client, remote, db_engine):
    signed_in = orcid_sign_in(client, remote)
    page = client.get("/oauth/review-profile", params={"token": review_address(signed_in)})
    assert 'value="Ada"' in page.text and 'value="ada_lovelace"' in page.text
    assert people(db_engine) == []
    assert "code" in hub_answer(create_after_review(client, signed_in, username="ada_l"))
    [unique_id] = people(db_engine)
    with Session(db_engine) as session:
        assert session.exec(select(User.username)).one() == "ada_l"
    assert is_valid_mfid(unique_id)
    with Session(db_engine) as session:
        assert session.exec(select(UserIdentity.issuer, UserIdentity.subject)).all() == [("https://orcid.org", ORCID)]


def test_non_orcid_login_for_a_stranger_is_denied_and_creates_nothing(client, remote, db_engine):
    page = refused(lab_sign_in(client, remote), "No Crucible account for this login")
    assert "Sign in another way" in page and f'href="{HUB_CALLBACK}?error=access_denied' in page
    assert people(db_engine) == []
    assert issued_codes(db_engine) == []


@pytest.mark.parametrize("claims, admitted", [({}, False), ({"hd": "gmail.com"}, False), ({"hd": "lab.example"}, True)])
def test_required_claims_admit_only_a_matching_id_token(client, remote, db_engine, configure, claims, admitted):
    configure(ORCID_ENTRY, {**LAB_ENTRY, "required_claims": {"hd": "lab.example"}})
    link(db_engine, LAB_ISSUER, "lab-user")
    query = start(client, remote, "lab")
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user", **claims}
    answer = finish(client, "/oauth/callback/lab", query)
    assert "code" in hub_answer(answer) if admitted else refused(answer, "You can't sign in with this login")
    with Session(db_engine) as session:
        assert session.exec(select(AuthEvent.event)).all() == (["sign_in"] if admitted else ["provider_refused"])


def test_linked_person_with_an_mfid_can_finish(client, remote, db_engine):
    unique_id = link(db_engine, LAB_ISSUER, "lab-user")
    assert "code" in hub_answer(lab_sign_in(client, remote))
    with Session(db_engine) as session:
        assert [session.get(User, row.user_id).unique_id for row in issued_codes(db_engine)] == [unique_id]


def test_same_subject_at_another_issuer_stays_separate(client, remote, db_engine):
    link(db_engine, "https://elsewhere.example", "lab-user")
    refused(lab_sign_in(client, remote), "No Crucible account for this login")


def test_orcid_shaped_subject_from_another_provider_gets_no_orcid_treatment(client, remote, db_engine):
    with Session(db_engine) as session, session.begin():
        session.add(User(unique_id=ORCID, first_name="Real", last_name="Researcher"))
    refused(lab_sign_in(client, remote, subject=ORCID), "No Crucible account for this login")
    assert issued_codes(db_engine) == []


def test_linked_service_account_is_refused(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user", is_service_account=True)
    refused(lab_sign_in(client, remote), "You can't sign in with this login")


def test_disabled_person_is_told_and_offered_no_other_way(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user", disabled_at=datetime.now(timezone.utc))
    page = refused(lab_sign_in(client, remote), "This account is disabled")
    assert "Contact an administrator." in page and "Sign in another way" not in page


def test_required_user_match_issues_a_code(client, remote, db_engine):
    unique_id = link(db_engine, LAB_ISSUER, "lab-user")
    assert "code" in hub_answer(lab_sign_in(client, remote, required_user=unique_id))


def test_required_user_mismatch_issues_no_code_and_returns_login_required(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user")
    other = account(db_engine, (LAB_ISSUER, "lab-other"), unique_id="0tmnyhfztdwc1000w2kspzsnh9")
    answer = hub_answer(lab_sign_in(client, remote, required_user=other))
    assert answer == {"error": "login_required", "state": LOGIN["state"]}
    assert issued_codes(db_engine) == []


def test_step_up_with_unknown_login_creates_nothing(client, remote, db_engine):
    other = account(db_engine, ("https://orcid.org", "0000-0001-5109-3700"), (LAB_ISSUER, "lab-other"))
    answer = hub_answer(orcid_sign_in(client, remote, required_user=other))
    assert answer["error"] == "login_required"
    assert len(people(db_engine)) == 1
    assert hub_answer(lab_sign_in(client, remote, required_user=other))["error"] == "login_required"
    assert len(people(db_engine)) == 1


def test_cancelling_the_review_creates_nothing_and_uses_up_the_sign_in(client, remote, db_engine):
    signed_in = orcid_sign_in(client, remote)
    token = review_address(signed_in)
    cancelled = client.post("/oauth/review-profile", data={"token": token, "decision": "cancel"}, follow_redirects=False)
    assert hub_answer(cancelled)["error"] == "access_denied"
    assert people(db_engine) == []
    used = create_after_review(client, signed_in)
    assert used.status_code == 400 and "error=access_denied" in used.text


def test_a_taken_username_keeps_the_review_open(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "someone", unique_id="0tmnyhfztdwc1000w2kspzsnh9", username="ada")
    signed_in = orcid_sign_in(client, remote)
    taken = create_after_review(client, signed_in, username="ada")
    assert taken.status_code == 409 and 'value="Lovelace"' in taken.text
    assert "code" in hub_answer(create_after_review(client, signed_in, username="ada_2"))


def test_the_review_page_works_only_in_the_browser_that_signed_in(client, remote):
    token = review_address(orcid_sign_in(client, remote))
    elsewhere = TestClient(client.app, base_url=API_URL)
    assert elsewhere.get("/oauth/review-profile", params={"token": token}).status_code == 400


def test_required_user_with_orcid_account(client, remote, db_engine):
    unique_id = link(db_engine, "https://orcid.org", ORCID)
    assert "code" in hub_answer(orcid_sign_in(client, remote, required_user=unique_id))
    other = account(db_engine, ("https://orcid.org", "0000-0001-5109-3700"), unique_id="0tmnyhfztdwc1000w2kspzsnh9")
    assert hub_answer(orcid_sign_in(client, remote, required_user=other))["error"] == "login_required"


@pytest.mark.parametrize("sent, expected", [
    ("access_denied", "access_denied"),
    ("login_required", "server_error"),
    ("server_error", "server_error"),
    ("temporarily_unavailable", "temporarily_unavailable"),
    ("something_else", "server_error"),
])
def test_provider_errors_reach_the_hub_as_standard_errors(client, remote, sent, expected):
    query = start(client, remote, "lab")
    response = client.get("/oauth/callback/lab", params={"error": sent, "error_description": "<b>x</b>", "state": query["state"][0]}, follow_redirects=False)
    assert hub_answer(response) == {"error": expected, "state": LOGIN["state"]}
    assert remote["login.example.org"].token_requests == []


def test_callback_without_a_code_is_a_server_error(client, remote):
    query = start(client, remote, "lab")
    response = client.get("/oauth/callback/lab", params={"state": query["state"][0]}, follow_redirects=False)
    assert hub_answer(response)["error"] == "server_error"


def test_provider_down_at_exchange_is_temporarily_unavailable(client, remote):
    query = start(client, remote, "lab")
    remote["login.example.org"].down = True
    assert hub_answer(finish(client, "/oauth/callback/lab", query))["error"] == "temporarily_unavailable"


def test_bad_token_is_a_server_error(client, remote):
    query = start(client, remote, "lab")
    remote["login.example.org"].claims = {"nonce": "another", "sub": "lab-user"}
    assert hub_answer(finish(client, "/oauth/callback/lab", query))["error"] == "server_error"


def test_discovery_down_at_start_tells_the_hub(client, remote):
    remote["login.example.org"].down = True
    response = client.get("/oauth/authorize", params={**LOGIN, "provider": "lab"}, follow_redirects=False)
    assert hub_answer(response) == {"error": "temporarily_unavailable", "state": LOGIN["state"]}
    assert "crucible_hub_login" not in response.cookies


def test_one_provider_down_leaves_the_other_working(client, remote):
    remote["login.example.org"].down = True
    assert hub_answer(client.get("/oauth/authorize", params={**LOGIN, "provider": "lab"}, follow_redirects=False))["error"] == "temporarily_unavailable"
    assert start(client, remote, "orcid")["client_id"] == ["APP-TEST"]


def test_invalid_login_record_never_redirects(client, remote):
    for params in ({"code": "c", "state": "unknown"}, {"error": "access_denied", "state": "unknown"}, {"code": "c"}):
        response = client.get("/oauth/callback/lab", params=params, follow_redirects=False)
        assert response.status_code == 400
        assert "location" not in response.headers


def test_login_record_is_single_use(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user")
    query = start(client, remote, "lab")
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    assert "code" in hub_answer(finish(client, "/oauth/callback/lab", query))
    assert finish(client, "/oauth/callback/lab", query).status_code == 400


def test_expired_login_record_never_redirects(client, remote, db_engine):
    query = start(client, remote, "lab")
    with Session(db_engine) as session, session.begin():
        session.exec(select(LoginTransaction)).one().expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert finish(client, "/oauth/callback/lab", query).status_code == 400


def test_unknown_kid_refetches_keys_once(client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user")
    fake = remote["login.example.org"]
    assert "code" in hub_answer(lab_sign_in(client, remote))
    rotated = RSAKey.generate_key(2048, parameters={"kid": "rotated"})
    fake.key = rotated
    fake.signing = lambda values: jwt.encode({"alg": "RS256", "kid": "rotated"}, values, rotated)
    assert "code" in hub_answer(lab_sign_in(client, remote))


def test_algorithm_not_advertised_refused(client, remote):
    other = RSAKey.generate_key(2048, parameters={"kid": "current"})
    fake = remote["login.example.org"]
    fake.key = other
    fake.metadata["id_token_signing_alg_values_supported"] = ["ES256"]
    fake.signing = lambda values: jwt.encode({"alg": "RS256", "kid": "current"}, values, other)
    assert hub_answer(lab_sign_in(client, remote))["error"] == "server_error"


def test_token_and_refresh_responses_include_auth_time(client, remote, db_engine):
    verifier = "v" * 43
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    signed_in = int(time.time()) - 5
    link(db_engine, "https://orcid.org", ORCID)
    query = start(client, remote, "orcid", code_challenge=challenge)
    remote["orcid.org"].claims = {"nonce": query["nonce"][0], "sub": ORCID, "auth_time": signed_in}
    code = hub_answer(finish(client, "/oauth/callback/orcid", query))["code"]
    exchanged = client.post("/oauth/token", auth=("crucible-hub", "hub-secret-padded-to-at-least-32-chars00"), data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": HUB_CALLBACK})
    assert exchanged.status_code == 200, exchanged.text
    body = exchanged.json()
    assert body["auth_time"] == signed_in
    refreshed = client.post("/oauth/token", auth=("crucible-hub", "hub-secret-padded-to-at-least-32-chars00"), data={"grant_type": "refresh_token", "refresh_token": body["refresh_token"]})
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["auth_time"] == body["auth_time"]


def test_auth_time_is_absent_when_the_provider_gives_none(client, remote, db_engine):
    link(db_engine, "https://orcid.org", ORCID)
    verifier = "v" * 43
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = start(client, remote, "orcid", code_challenge=challenge)
    remote["orcid.org"].claims = {"nonce": query["nonce"][0], "sub": ORCID}
    code = hub_answer(finish(client, "/oauth/callback/orcid", query))["code"]
    exchanged = client.post("/oauth/token", auth=("crucible-hub", "hub-secret-padded-to-at-least-32-chars00"), data={"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": HUB_CALLBACK})
    assert "auth_time" not in exchanged.json()


def test_a_list_without_orcid_is_allowed(client, remote, configure, db_engine):
    configure(LAB_ENTRY)
    assert "CRUCIBLE_AUTH_PROVIDERS" not in missing_required_settings()
    link(db_engine, LAB_ISSUER, "lab-user")
    query = start(client, remote)
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    assert "code" in hub_answer(finish(client, "/oauth/callback/lab", query))
    assert client.get("/oauth/callback/orcid", params={"code": "c", "state": "unknown"}, follow_redirects=False).status_code == 400


def test_failure_detail_is_not_sent_to_the_hub(client, remote):
    query = start(client, remote, "lab")
    remote["login.example.org"].claims = {"nonce": "secret-looking-value", "sub": "lab-user"}
    location = finish(client, "/oauth/callback/lab", query).headers["location"]
    assert "secret-looking-value" not in location
    assert set(parse_qs(urlparse(location).query)) == {"error", "state", "iss"}


@pytest.fixture
def oauth_client(db_engine, configure, remote):
    app = FastAPI()
    for router in (routes.callback_router, auth_routes.router, oauth_routes.router, oauth_routes.discovery):
        app.include_router(router)
    app.dependency_overrides[get_engine] = lambda: db_engine
    with TestClient(app, base_url=API_URL) as test_client:
        yield test_client


OAUTH_VERIFIER = "k" * 43
OAUTH_LOGIN = {
    "response_type": "code", "client_id": "crucible-hub", "redirect_uri": HUB_CALLBACK, "state": "client-state-123456789",
    "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(OAUTH_VERIFIER.encode()).digest()).rstrip(b"=").decode(), "code_challenge_method": "S256",
}


def authorize(client, **changes):
    params = {name: value for name, value in {**OAUTH_LOGIN, **changes}.items() if value is not None}
    return client.get("/oauth/authorize", params=params, follow_redirects=False)


def client_answer(response):
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(HUB_CALLBACK + "?")
    return {name: values[0] for name, values in parse_qs(urlparse(response.headers["location"]).query).items()}


def test_standard_authorization_runs_through_to_tokens(oauth_client, remote, db_engine):
    link(db_engine, LAB_ISSUER, "lab-user")
    started = authorize(oauth_client, provider="lab")
    assert started.status_code == 302, started.text
    query = parse_qs(urlparse(started.headers["location"]).query)
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    answer = client_answer(finish(oauth_client, "/oauth/callback/lab", query))
    assert (answer["state"], answer["iss"]) == (OAUTH_LOGIN["state"], API_URL)
    tokens = oauth_client.post("/oauth/token", auth=("crucible-hub", "hub-secret-padded-to-at-least-32-chars00"), data={
        "grant_type": "authorization_code", "code": answer["code"], "code_verifier": OAUTH_VERIFIER, "redirect_uri": HUB_CALLBACK,
    })
    assert tokens.status_code == 200, tokens.text


@pytest.mark.parametrize("changes", [{"client_id": "nobody"}, {"redirect_uri": "https://evil.example/cb"}, {"client_id": None}])
def test_unknown_client_or_redirect_is_never_redirected_to(oauth_client, changes):
    assert authorize(oauth_client, **changes).status_code == 400


@pytest.mark.parametrize("changes,error", [
    ({"response_type": "token"}, "unsupported_response_type"),
    ({"response_type": None}, "unsupported_response_type"),
    ({"code_challenge": None, "code_challenge_method": None}, "invalid_request"),
    ({"code_challenge_method": "plain"}, "invalid_request"),
    ({"code_challenge_method": None}, "invalid_request"),
])
def test_other_errors_go_back_to_the_client_with_state_and_iss(oauth_client, changes, error):
    answer = client_answer(authorize(oauth_client, **changes))
    assert answer == {"error": error, "state": OAUTH_LOGIN["state"], "iss": API_URL}


def test_repeated_parameters_are_refused(oauth_client):
    from urllib.parse import urlencode

    query = urlencode(list(OAUTH_LOGIN.items()) + [("client_id", "crucible-hub")])
    assert oauth_client.get(f"/oauth/authorize?{query}", follow_redirects=False).status_code == 400


def test_metadata_names_the_same_issuer_as_redirects(oauth_client):
    from authlib.oauth2.rfc8414 import AuthorizationServerMetadata

    metadata = oauth_client.get("/.well-known/oauth-authorization-server").json()
    AuthorizationServerMetadata(metadata).validate()
    assert metadata["issuer"] == API_URL and metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["authorization_response_iss_parameter_supported"] is True


def test_no_metadata_without_clients(oauth_client, monkeypatch):
    monkeypatch.setenv("HUB_AUTH_ENABLED", "false")
    get_settings.cache_clear()
    assert oauth_client.get("/.well-known/oauth-authorization-server").status_code == 404


def test_a_sign_in_records_the_client_it_came_through(oauth_client, remote, db_engine):
    from app.tables import AuthEvent

    link(db_engine, LAB_ISSUER, "lab-user")
    client_answer(lab_sign_in(oauth_client, remote))
    with Session(db_engine) as session:
        assert session.exec(select(AuthEvent.client_id).where(AuthEvent.event == "sign_in")).all() == ["crucible-hub"]


def test_a_provider_sign_in_for_a_public_client_waits_for_the_persons_allow(oauth_client, remote, db_engine, monkeypatch):
    for name in ("HUB_AUTH_ENABLED", "HUB_AUTH_CLIENT_ID", "HUB_AUTH_CLIENT_SECRET", "HUB_AUTH_CALLBACK_URI"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("CRUCIBLE_AUTH_CLIENTS", json.dumps([{"key": "nanocrucible", "client_id": "nano-crucible", "display_name": "nano-crucible", "type": "public", "redirect_uris": ["http://127.0.0.1/callback"]}]))
    get_settings.cache_clear()
    link(db_engine, LAB_ISSUER, "lab-user")
    started = authorize(oauth_client, client_id="nano-crucible", redirect_uri="http://127.0.0.1:40123/callback", provider="lab")
    query = parse_qs(urlparse(started.headers["location"]).query)
    remote["login.example.org"].claims = {"nonce": query["nonce"][0], "sub": "lab-user"}
    page = finish(oauth_client, "/oauth/callback/lab", query)
    assert page.status_code == 200 and "location" not in page.headers and "Allow" in page.text
    assert "http://127.0.0.1:40123/callback?code=" in page.text


def test_the_sign_in_cookie_goes_only_to_the_callback_address_of_its_provider(client, remote):
    for key, path in (("lab", "/oauth/callback"), ("orcid", "/oauth/callback")):
        client.cookies.clear()
        start(client, remote, key)
        assert [cookie.path for cookie in client.cookies.jar if cookie.name.startswith("crucible_hub_login")] == [path]
