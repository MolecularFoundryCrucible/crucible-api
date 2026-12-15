import json
import base64
import hashlib
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlmodel import Session, select

from app.api.main import app
from app.tables import AuthEvent, LoginTransaction, TokenFamily, User, UserIdentity
from app.auth.authentication import authenticate_user
from app.auth.tokens import issue_tokens
from tests.auth.test_auth_providers import LAB_ENTRY, ORCID_ENTRY, remote, set_providers  # noqa: F401

ORCID_ISSUER = "https://orcid.org"
LAB_ISSUER = "https://login.example.org/realms/lab"
ADA = "0tmnyhfztdwc1000w2kspzsnh0"
BOB = "0tmnyhfztdwc1000w2kspzsnh1"
ADA_ORCID = "0000-0002-1825-0097"
BOB_ORCID = "0000-0001-5109-3700"
SIGN_IN_CALLBACK = "https://crucible.lbl.gov/hub/auth/callback"
LINK_CALLBACK = "https://crucible.lbl.gov/hub/auth/link/callback"
HUB = ("crucible-hub", "test-only-secret-padded-to-32-characters")
VERIFIER = "v" * 43
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


@pytest.fixture
def world(remote, client, db_engine, monkeypatch):  # noqa: F811
    import app.api.routes.browser_sign_in as hub_routes

    for name, value in {"HUB_AUTH_CALLBACK_URI": f"{SIGN_IN_CALLBACK},{LINK_CALLBACK}", "HUB_AUTH_PUBLIC_API_URL": "http://localhost:7777",
                        "HUB_AUTH_ENABLED": "true", "HUB_AUTH_CLIENT_SECRET": HUB[1], "HUB_AUTH_CLIENT_ID": HUB[0]}.items():
        monkeypatch.setenv(name, value)
    from app.config import get_settings
    get_settings.cache_clear()
    monkeypatch.setattr(hub_routes, "get_api_root_path", lambda: "")
    app.dependency_overrides.pop(authenticate_user, None)
    with Session(db_engine) as session:
        for unique_id, orcid in ((ADA, ADA_ORCID), (BOB, BOB_ORCID)):
            user = User(unique_id=unique_id, username=unique_id[-4:], first_name="A", last_name="B", email=None)
            session.add(user)
            session.flush()
            session.add(UserIdentity(user_id=user.id, issuer=ORCID_ISSUER, subject=orcid, verified_at=datetime.now(timezone.utc)))
        session.commit()
    return remote, client, db_engine


def user_id(engine, unique_id):
    with Session(engine) as session:
        return session.exec(select(User.id).where(User.unique_id == unique_id)).one()


def hub_session(engine, unique_id, *, age=timedelta(seconds=5)):
    return issue_tokens(engine, user_id(engine, unique_id), "crucible-hub", auth_time=datetime.now(timezone.utc) - age).access_token


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def provider_sign_in(world, start_url, *, subject, provider="lab", auth_time=0, email="ada@lab.example", keep_cookie=True, prompt="login", answer="add"):
    fakes, client, _ = world
    opened = client.get(urlparse(start_url).path + "?" + urlparse(start_url).query, follow_redirects=False)
    assert opened.status_code == 302, opened.text
    query = parse_qs(urlparse(opened.headers["location"]).query)
    assert (query.get("max_age"), query["prompt"]) == ((["0"] if prompt == "login" else None), [prompt])
    fake = fakes["login.example.org" if provider == "lab" else "orcid.org"]
    fake.claims = {"nonce": query["nonce"][0], "sub": subject, "email": email, **({} if auth_time is None else {"auth_time": int(time.time()) - auth_time})}
    if not keep_cookie:
        client.cookies.clear()
    path = "/oauth/callback/lab" if provider == "lab" else "/oauth/callback/orcid"
    response = client.get(path, params={"code": "provider-code", "state": query["state"][0]}, follow_redirects=False)
    if answer is None or urlparse(response.headers.get("location", "")).path != "/oauth/link/review":
        return response
    return client.post("/oauth/link/review", data={"token": review_token(response), "decision": answer}, follow_redirects=False)


def review_token(response):
    location = urlparse(response.headers["location"])
    assert location.path == "/oauth/link/review", response.headers["location"]
    return parse_qs(location.query)["token"][0]


def start_link(world, session_token, provider="lab", hub_state="link-hub-state-0001"):
    _, client, _ = world
    started = client.post(f"/account/identities/{provider}/link", headers=bearer(session_token), json={"callback_uri": LINK_CALLBACK, "state": hub_state, "code_challenge": CHALLENGE})
    assert started.status_code == 200, started.text
    return started.json()["authorization_url"]


def link_code(response):
    assert response.status_code == 303, response.text
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert response.headers["location"].startswith(LINK_CALLBACK)
    return query["code"][0]


def refusal(response):
    assert response.status_code == 303, response.text
    return parse_qs(urlparse(response.headers["location"]).query)["error"][0]


def code_body(code, session_token):
    return {"code": code, "code_verifier": VERIFIER, "redirect_uri": LINK_CALLBACK, "session_token": session_token}


def linked(world, issuer=LAB_ISSUER):
    with Session(world[2]) as session:
        return [(row.user_id, row.subject, row.verified_at is not None) for row in session.exec(select(UserIdentity).where(UserIdentity.issuer == issuer)).all()]


def test_link_adds_a_verified_login_after_the_person_confirms_it(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    signed_in = provider_sign_in(world, start_link(world, ada), subject="ada-lab", answer=None)
    page = client.get("/oauth/link/review", params={"token": review_token(signed_in)})
    assert page.status_code == 200
    assert all(text in page.text for text in ("Add Example Lab as a sign-in method?", "ada@lab.example", "A B (snh0)", ">Add</button>"))
    assert linked(world) == []
    code = link_code(client.post("/oauth/link/review", data={"token": review_token(signed_in), "decision": "add"}, follow_redirects=False))
    assert linked(world) == []
    confirmed = client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada))
    assert confirmed.status_code == 201, confirmed.text
    assert linked(world) == [(user_id(engine, ADA), "ada-lab", True)]
    listed = client.get("/account/identities", headers=bearer(ada)).json()
    assert [(item["provider_key"], item["label"], item["orcid"]) for item in listed] == [("orcid", None, ADA_ORCID), ("lab", "ada@lab.example", None)]
    with Session(engine) as session:
        assert session.exec(select(AuthEvent.event)).all() == ["identity_linked"]


def test_cancelling_the_confirmation_writes_nothing_and_ends_the_link(world):
    _, client, engine = world
    signed_in = provider_sign_in(world, start_link(world, hub_session(engine, ADA)), subject="ada-lab", answer=None)
    cancelled = client.post("/oauth/link/review", data={"token": review_token(signed_in), "decision": "cancel"}, follow_redirects=False)
    assert refusal(cancelled) == "access_denied"
    assert client.post("/oauth/link/review", data={"token": review_token(signed_in), "decision": "add"}, follow_redirects=False).status_code == 400
    assert linked(world) == []


def test_the_confirmation_page_opens_only_in_the_browser_that_signed_in(world):
    _, client, engine = world
    signed_in = provider_sign_in(world, start_link(world, hub_session(engine, ADA)), subject="ada-lab", answer=None)
    client.cookies.clear()
    gone = client.get("/oauth/link/review", params={"token": review_token(signed_in)})
    assert gone.status_code == 400 and f'<a href="{LINK_CALLBACK}?error=access_denied' in gone.text
    assert client.post("/oauth/link/review", data={"token": review_token(signed_in), "decision": "add"}, follow_redirects=False).status_code == 400


def test_victim_opening_attackers_link_address_writes_nothing(world):
    _, client, engine = world
    attacker, victim = hub_session(engine, BOB), hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, attacker), subject="victim-lab"))
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, victim)).status_code == 401
    assert linked(world) == []


def test_attackers_login_cannot_be_linked_to_victims_account(world):
    _, client, engine = world
    attacker, victim = hub_session(engine, BOB), hub_session(engine, ADA)
    start_link(world, victim, hub_state="victims-hub-state-01")
    attackers_code = link_code(provider_sign_in(world, start_link(world, attacker, hub_state="attacker-hub-state1"), subject="attacker-lab"))
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(attackers_code, victim)).status_code == 401
    assert linked(world) == []


def test_link_callback_without_the_browser_cookie_refused(world):
    _, _, engine = world
    response = provider_sign_in(world, start_link(world, hub_session(engine, ADA)), subject="ada-lab", keep_cookie=False)
    assert response.status_code == 400


def test_start_address_is_single_use(world):
    _, client, engine = world
    start = start_link(world, hub_session(engine, ADA))
    path = urlparse(start).path + "?" + urlparse(start).query
    assert client.get(path, follow_redirects=False).status_code == 302
    assert client.get(path, follow_redirects=False).status_code == 400


def test_link_code_is_single_use_and_cannot_sign_in(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab"))
    assert client.post("/oauth/token", auth=HUB, data={"grant_type": "authorization_code", "code": code, "code_verifier": VERIFIER, "redirect_uri": LINK_CALLBACK}).json()["error"] == "invalid_grant"
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 201
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 401


def test_sign_in_code_cannot_confirm_a_link(world):
    fakes, client, engine = world
    started = client.get("/oauth/authorize", params={"client_id": "crucible-hub", "redirect_uri": SIGN_IN_CALLBACK, "state": "sign-in-state-00001", "code_challenge": CHALLENGE,
                                                    "code_challenge_method": "S256", "response_type": "code", "provider": "orcid"}, follow_redirects=False)
    query = parse_qs(urlparse(started.headers["location"]).query)
    fakes["orcid.org"].claims = {"nonce": query["nonce"][0], "sub": ADA_ORCID}
    finished = client.get("/oauth/callback/orcid", params={"code": "c", "state": query["state"][0]}, follow_redirects=False)
    sign_in_code = parse_qs(urlparse(finished.headers["location"]).query)["code"][0]
    assert client.post("/oauth/link/confirm", auth=HUB, json={**code_body(sign_in_code, hub_session(engine, ADA)), "redirect_uri": SIGN_IN_CALLBACK}).status_code == 401


def test_api_key_and_stale_session_are_refused(world, auth_as):
    _, client, engine = world
    stale = hub_session(engine, ADA, age=timedelta(hours=1))
    body = {"callback_uri": LINK_CALLBACK, "state": "link-hub-state-0001", "code_challenge": CHALLENGE}
    assert client.post("/account/identities/lab/link", headers=bearer(stale), json=body).json()["detail"]["code"] == "insufficient_user_authentication"
    assert client.delete("/account/identities/1", headers=bearer(stale)).status_code == 401
    auth_as(ADA)
    assert client.post("/account/identities/lab/link", json=body).json()["detail"]["code"] == "hub_session_required"
    assert client.delete("/account/identities/1").json()["detail"]["code"] == "hub_session_required"


def test_provider_must_have_asked_to_sign_in_again(world):
    _, _, engine = world
    ada = hub_session(engine, ADA)
    for auth_time in (3600, None):
        refused = provider_sign_in(world, start_link(world, ada), subject="ada-lab", auth_time=auth_time)
        assert parse_qs(urlparse(refused.headers["location"]).query)["error"] == ["login_required"]


def test_a_provider_without_max_age_links_after_the_person_picks_the_account(world, monkeypatch):
    set_providers(monkeypatch, ORCID_ENTRY, {**LAB_ENTRY, "max_age_supported": False})
    _, client, engine = world
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab", auth_time=None, prompt="select_account"))
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 201
    assert linked(world) == [(user_id(engine, ADA), "ada-lab", True)]


@pytest.mark.parametrize("subject, provider, status", [
    ("bob-lab", "lab", "linked_to_another_account"),
    (BOB_ORCID, "orcid", "linked_to_another_account"),
    ("ada-second-lab", "lab", "provider_already_linked"),
])
def test_the_confirmation_page_refuses_a_login_that_cannot_be_added(world, subject, provider, status):
    _, client, engine = world
    with Session(engine) as session:
        session.add(UserIdentity(user_id=user_id(engine, BOB), issuer=LAB_ISSUER, subject="bob-lab"))
        session.add(UserIdentity(user_id=user_id(engine, ADA), issuer=LAB_ISSUER, subject="ada-lab"))
        session.commit()
    ada = hub_session(engine, ADA)
    signed_in = provider_sign_in(world, start_link(world, ada, provider), subject=subject, provider=provider, answer=None)
    title = "Example Lab login already added" if status == "provider_already_linked" else "Login already in use"
    assert title in client.get("/oauth/link/review", params={"token": review_token(signed_in)}).text
    answered = client.post("/oauth/link/review", data={"token": review_token(signed_in), "decision": "add"}, follow_redirects=False)
    assert refusal(answered) == status


def test_a_second_orcid_is_refused_even_when_it_is_another_persons_id(world):
    _, client, engine = world
    with Session(engine) as session:
        session.add(User(unique_id="0000-0003-0000-0003", username="carl", first_name="C", last_name="D", email=None))
        session.commit()
    ada = hub_session(engine, ADA)
    for subject, status in (("0000-0004-0000-0004", "provider_already_linked"), ("0000-0003-0000-0003", "provider_already_linked")):
        assert refusal(provider_sign_in(world, start_link(world, ada, "orcid"), subject=subject, provider="orcid")) == status


def test_another_accounts_orcid_id_is_linked_elsewhere(world):
    _, client, engine = world
    with Session(engine) as session:
        session.add(User(unique_id="0000-0003-0000-0003", username="carl", first_name="C", last_name="D", email=None))
        dana = User(unique_id="0tmnyhfztdwc1000w2kspzsnh2", username="dana", first_name="D", last_name="E", email=None)
        session.add(dana)
        session.flush()
        session.add(UserIdentity(user_id=dana.id, issuer=LAB_ISSUER, subject="dana-lab"))
        session.commit()
    dana = hub_session(engine, "0tmnyhfztdwc1000w2kspzsnh2")
    assert refusal(provider_sign_in(world, start_link(world, dana, "orcid"), subject="0000-0003-0000-0003", provider="orcid")) == "linked_to_another_account"


def test_linking_a_login_already_on_the_account_skips_the_page_and_verifies_it(world):
    _, client, engine = world
    with Session(engine) as session:
        row = session.exec(select(UserIdentity).where(UserIdentity.subject == ADA_ORCID)).one()
        row.verified_at = None
        session.add(row)
        session.commit()
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada, "orcid"), subject=ADA_ORCID, provider="orcid", answer=None))
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 200
    assert (user_id(engine, ADA), ADA_ORCID, True) in linked(world, ORCID_ISSUER)


def test_the_last_login_that_can_confirm_a_recent_sign_in_cannot_be_unlinked(world, monkeypatch):
    set_providers(monkeypatch, ORCID_ENTRY, {**LAB_ENTRY, "max_age_supported": False})
    _, client, engine = world
    with Session(engine) as session:
        session.add(UserIdentity(user_id=user_id(engine, ADA), issuer=LAB_ISSUER, subject="ada-lab", verified_at=datetime.now(timezone.utc)))
        session.commit()
    ada = hub_session(engine, ADA)
    orcid = next(row["id"] for row in client.get("/account/identities", headers=bearer(ada)).json() if row["orcid"] == ADA_ORCID)
    response = client.delete(f"/account/identities/{orcid}", headers=bearer(ada))
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "last_step_up_method")


def test_last_method_cannot_be_unlinked(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    only = client.get("/account/identities", headers=bearer(ada)).json()[0]["id"]
    response = client.delete(f"/account/identities/{only}", headers=bearer(ada))
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "last_sign_in_method")


def test_unlink_ends_other_sessions_keeps_this_one_and_voids_live_links(world):
    _, client, engine = world
    ada, other = hub_session(engine, ADA), hub_session(engine, ADA)
    pending = link_code(provider_sign_in(world, start_link(world, ada, hub_state="pending-hub-state-01"), subject="ada-second-lab", email="second@lab.example"))
    waiting = provider_sign_in(world, start_link(world, ada, hub_state="waiting-hub-state-01"), subject="ada-third-lab", answer=None)
    client.post("/oauth/link/confirm", auth=HUB, json=code_body(link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab")), ada))
    orcid_row = next(item for item in client.get("/account/identities", headers=bearer(ada)).json() if item["provider_key"] == "orcid")
    assert client.delete(f"/account/identities/{orcid_row['id']}", headers=bearer(ada)).status_code == 204
    assert client.get("/account/identities", headers=bearer(ada)).status_code == 200
    assert client.get("/account/identities", headers=bearer(other)).status_code == 401
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(pending, ada)).status_code == 401
    assert client.post("/oauth/link/review", data={"token": review_token(waiting), "decision": "add"}, follow_redirects=False).status_code == 400
    assert linked(world, ORCID_ISSUER) == [(user_id(engine, BOB), BOB_ORCID, True)]
    with Session(engine) as session:
        assert session.exec(select(AuthEvent.event)).all() == ["identity_linked", "identity_unlinked"]


def test_a_link_belongs_to_the_client_whose_session_started_it(world, monkeypatch):
    _, client, engine = world
    for name in ("HUB_AUTH_ENABLED", "HUB_AUTH_CLIENT_ID", "HUB_AUTH_CALLBACK_URI", "HUB_AUTH_CLIENT_SECRET"):
        monkeypatch.delenv(name)
    clients = [{"key": key, "client_id": client_id, "display_name": key, "type": "confidential", "redirect_uris": [SIGN_IN_CALLBACK, LINK_CALLBACK]} for key, client_id in (("hub", HUB[0]), ("other", "other-app"))]
    monkeypatch.setenv("CRUCIBLE_AUTH_CLIENTS", json.dumps(clients))
    monkeypatch.setenv("OAUTH_HUB_CLIENT_SECRET", "h" * 40)
    monkeypatch.setenv("OAUTH_OTHER_CLIENT_SECRET", "o" * 40)
    from app.config import get_settings
    get_settings.cache_clear()
    hub, other = (HUB[0], "h" * 40), ("other-app", "o" * 40)
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab"))
    assert client.post("/oauth/link/confirm", auth=other, json=code_body(code, ada)).status_code == 401
    other_session = issue_tokens(engine, user_id(engine, ADA), "other-app", auth_time=datetime.now(timezone.utc)).access_token
    assert client.post("/oauth/link/confirm", auth=hub, json=code_body(code, other_session)).status_code == 401
    assert client.post("/oauth/link/confirm", auth=hub, json=code_body(code, ada)).status_code == 201


def test_only_the_session_that_started_a_link_can_confirm_it(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab"))
    other_tab = hub_session(engine, ADA)
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, other_tab)).status_code == 401
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 201


def test_confirming_needs_a_recent_sign_in_again(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    code = link_code(provider_sign_in(world, start_link(world, ada), subject="ada-lab"))
    with Session(engine) as session:
        for family in session.exec(select(TokenFamily)).all():
            family.auth_time = datetime.now(timezone.utc) - timedelta(minutes=11)
            session.add(family)
        session.commit()
    refused = client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada))
    assert (refused.status_code, refused.json()["detail"]["code"]) == (401, "insufficient_user_authentication")
    assert linked(world) == []


def test_start_address_expires_after_two_minutes(world):
    _, client, engine = world
    start_url = start_link(world, hub_session(engine, ADA))
    with Session(engine) as session:
        transaction = session.exec(select(LoginTransaction).where(LoginTransaction.purpose == "link")).one()
        transaction.created_at = datetime.now(timezone.utc) - timedelta(seconds=121)
        session.add(transaction)
        session.commit()
    assert client.get(urlparse(start_url).path + "?" + urlparse(start_url).query, follow_redirects=False).status_code == 400


def test_link_starts_are_limited(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    for number in range(5):
        start_link(world, ada, hub_state=f"link-hub-state-{number:04d}")
    refused = client.post("/account/identities/lab/link", headers=bearer(ada), json={"callback_uri": LINK_CALLBACK, "state": "link-hub-state-0099", "code_challenge": CHALLENGE})
    assert (refused.status_code, refused.json()["detail"]["code"], refused.headers["retry-after"]) == (429, "too_many_links", "600")


def test_link_routes_record_the_client(world):
    _, client, engine = world
    ada = hub_session(engine, ADA)
    start_url = start_link(world, ada)
    assert urlparse(start_url).path == "/oauth/link/start"
    code = link_code(provider_sign_in(world, start_url, subject="ada-lab"))
    assert client.post("/oauth/link/confirm", auth=HUB, json=code_body(code, ada)).status_code == 201
    with Session(engine) as session:
        assert session.exec(select(AuthEvent.client_id).where(AuthEvent.event == "identity_linked")).all() == [HUB[0]]


def test_a_password_counts_as_a_way_to_sign_in_when_unlinking(world, monkeypatch):
    from app.auth.passwords import store_password
    from app.config import get_settings

    _, client, engine = world
    for name, value in {"CRUCIBLE_AUTH_PEPPER": "p" * 40, "CRUCIBLE_AUTH_PEPPER_ID": "one", "CRUCIBLE_AUTH_ARGON2_MEMORY_KIB": "19456", "CRUCIBLE_AUTH_ARGON2_TIME_COST": "2"}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    with Session(engine) as session:
        store_password(session, session.get(User, user_id(engine, ADA)), "violet ladder under quiet rain")
        session.commit()
    ada = hub_session(engine, ADA)
    only = client.get("/account/identities", headers=bearer(ada)).json()[0]["id"]
    assert client.delete(f"/account/identities/{only}", headers=bearer(ada)).status_code == 204
