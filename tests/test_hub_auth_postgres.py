import base64
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.tables import LoginCode, RefreshToken, TokenFamily, User
from app.auth.login_transactions import exchange_handoff_code
from app.auth.tokens import InvalidGrant, access_token_user, issue_tokens, refresh_tokens, revoke_tokens
from tests.people import internal_id

pytestmark = pytest.mark.usefixtures("hub_client_registered")


NOW = datetime(2026, 9, 28, tzinfo=timezone.utc)
USER = "0000-0000-0000-0001"


@pytest.fixture(autouse=True)
def human(db_engine):
    with Session(db_engine) as session, session.begin():
        session.add(User(unique_id=USER, first_name="Test", last_name="Human"))


def test_exchange_rolls_back_code_and_family_on_issuance_failure(db_engine, monkeypatch):
    verifier = "v" * 43
    code = "c" * 64
    code_hash = hashlib.sha256(code.encode()).hexdigest()
    callback = "https://example.test/hub/auth/callback"
    with Session(db_engine) as session, session.begin():
        session.add(LoginCode(
            code_hash=code_hash, user_id=internal_id(session, USER), user_unique_id=USER, client_id="crucible-hub", callback_uri=callback,
            code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
            created_at=NOW, expires_at=NOW + timedelta(minutes=1),
        ))

    def fail(*args):
        raise RuntimeError("simulated issuance failure")

    with monkeypatch.context() as patch:
        patch.setattr("app.auth.tokens._issue_access", fail)
        with pytest.raises(RuntimeError, match="simulated"):
            exchange_handoff_code(db_engine, code, verifier, "crucible-hub", callback, now=NOW)
    with Session(db_engine) as session:
        assert session.get(LoginCode, code_hash).consumed_at is None
        assert session.exec(select(TokenFamily)).all() == []
    pair = exchange_handoff_code(db_engine, code, verifier, "crucible-hub", callback, now=NOW)
    with Session(db_engine) as session:
        assert access_token_user(session, pair.access_token, now=NOW) == internal_id(session, USER)
    with pytest.raises(InvalidGrant):
        exchange_handoff_code(db_engine, code, verifier, "crucible-hub", callback, now=NOW)


def test_concurrent_refresh_keeps_the_session_and_a_later_replay_ends_it(db_engine):
    first = issue_tokens(db_engine, internal_id(db_engine, USER), "crucible-hub", now=NOW)
    barrier = threading.Barrier(2)
    waited = threading.local()

    def after_read(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT") and "FROM hubrefreshtoken" in statement and "FOR UPDATE" not in statement and not getattr(waited, "done", False):
            waited.done = True
            barrier.wait(timeout=10)

    def refresh():
        try:
            return refresh_tokens(db_engine, first.refresh_token, "crucible-hub", now=NOW + timedelta(minutes=1))
        except InvalidGrant:
            return None

    event.listen(db_engine, "after_cursor_execute", after_read)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: refresh(), range(2)))
    finally:
        event.remove(db_engine, "after_cursor_execute", after_read)
    issued = [result for result in results if result is not None]
    assert len(issued) == 2
    with Session(db_engine) as session:
        assert access_token_user(session, issued[0].access_token, now=NOW + timedelta(minutes=1)) == access_token_user(session, issued[1].access_token, now=NOW + timedelta(minutes=1))
    refresh_tokens(db_engine, issued[0].refresh_token, "crucible-hub", now=NOW + timedelta(minutes=2))
    with pytest.raises(InvalidGrant):
        refresh_tokens(db_engine, issued[1].refresh_token, "crucible-hub", now=NOW + timedelta(minutes=3))
    with pytest.raises(InvalidGrant):
        refresh_tokens(db_engine, first.refresh_token, "crucible-hub", now=NOW + timedelta(minutes=3))


@pytest.mark.parametrize("first_operation", ["refresh", "revoke"])
def test_logout_and_refresh_serialize_without_restoring_session(db_engine, first_operation):
    pair = issue_tokens(db_engine, internal_id(db_engine, USER), "crucible-hub", now=NOW)
    both_read = threading.Barrier(2)
    first_finished = threading.Event()
    operation = threading.local()

    def after_read(connection, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT") and "FROM hubrefreshtoken" in statement and "FOR UPDATE" not in statement:
            both_read.wait(timeout=10)

    def before_lock(connection, cursor, statement, parameters, context, executemany):
        if "FROM hubtokenfamily" in statement and "FOR UPDATE" in statement and operation.name != first_operation:
            assert first_finished.wait(timeout=10)

    def run(name):
        operation.name = name
        try:
            if name == "revoke":
                return revoke_tokens(db_engine, pair.refresh_token, "crucible-hub", now=NOW)
            try:
                return refresh_tokens(db_engine, pair.refresh_token, "crucible-hub", now=NOW)
            except InvalidGrant:
                return None
        finally:
            if name == first_operation:
                first_finished.set()

    event.listen(db_engine, "after_cursor_execute", after_read)
    event.listen(db_engine, "before_cursor_execute", before_lock)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            refreshed, _ = list(pool.map(run, ["refresh", "revoke"]))
    finally:
        event.remove(db_engine, "after_cursor_execute", after_read)
        event.remove(db_engine, "before_cursor_execute", before_lock)
    assert (refreshed is not None) == (first_operation == "refresh")
    for tokens in [pair] + ([refreshed] if refreshed else []):
        with Session(db_engine) as session, pytest.raises(InvalidGrant):
            access_token_user(session, tokens.access_token, now=NOW)
        with pytest.raises(InvalidGrant):
            refresh_tokens(db_engine, tokens.refresh_token, "crucible-hub", now=NOW)


def test_cleanup_respects_foreign_keys_and_preserves_live_family(db_engine):
    from app.auth.cleanup import cleanup_sign_in_records

    expired = issue_tokens(db_engine, internal_id(db_engine, USER), "crucible-hub", now=NOW - timedelta(days=31))
    live = issue_tokens(db_engine, internal_id(db_engine, USER), "crucible-hub", now=NOW)
    preview = cleanup_sign_in_records(db_engine, now=NOW, batch_size=1)
    assert preview["hubtokenfamily"] == 1
    counts = cleanup_sign_in_records(db_engine, commit=True, now=NOW, batch_size=1)
    assert counts == preview
    with Session(db_engine) as session:
        assert access_token_user(session, live.access_token, now=NOW) == internal_id(session, USER)
        assert len(session.exec(select(TokenFamily)).all()) == 1
        assert len(session.exec(select(RefreshToken)).all()) == 1
    with pytest.raises(InvalidGrant):
        refresh_tokens(db_engine, expired.refresh_token, "crucible-hub", now=NOW)
