import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import config
from app.auth import throttle
from app.auth.password_links import LinkRefused, issue_link, use_link
from app.tables import PasswordToken, User

NEW = "violet ladder under quiet rain"


@pytest.fixture(autouse=True)
def fast_settings(monkeypatch):
    for name, value in {"CRUCIBLE_AUTH_ARGON2_MEMORY_KIB": "19456", "CRUCIBLE_AUTH_ARGON2_TIME_COST": "2", "CRUCIBLE_AUTH_PEPPER": "p" * 40, "CRUCIBLE_AUTH_PEPPER_ID": "one"}.items():
        monkeypatch.setenv(name, value)
    config.get_settings.cache_clear()
    monkeypatch.setattr(throttle, "_slots", None)


@pytest.fixture(autouse=True)
def ada_user(db_engine):
    with Session(db_engine) as session:
        session.add(User(unique_id="0tmnyhfztdwc1000w2kspzsnh0", username="ada", first_name="A", last_name="B"))
        session.commit()


def ada(session):
    return session.exec(select(User)).one()


def test_two_tabs_cannot_both_use_a_link(db_engine):
    with Session(db_engine) as session, session.begin():
        token, _ = issue_link(session, ada(session), "setup", actor=None)
    barrier = threading.Barrier(2)

    def use(password):
        barrier.wait(timeout=10)
        try:
            with Session(db_engine) as session, session.begin():
                use_link(session, token, password)
            return True
        except LinkRefused:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(use, (NEW, NEW + " too")))
    assert sorted(results) == [False, True]


def test_parallel_issues_leave_one_live_link(db_engine):
    barrier = threading.Barrier(4)

    def issue(_):
        barrier.wait(timeout=10)
        with Session(db_engine) as session, session.begin():
            return issue_link(session, ada(session), "setup", actor=None)[0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens = list(pool.map(issue, range(4)))
    assert len(set(tokens)) == 4
    with Session(db_engine) as session:
        live = session.exec(select(PasswordToken).where(PasswordToken.consumed_at == None, PasswordToken.voided_at == None)).all()  # noqa: E711
    assert len(live) == 1


def test_the_index_refuses_a_second_live_link(db_engine):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    with Session(db_engine) as session:
        user_id = ada(session).id
        for digest in ("a" * 64, "b" * 64):
            session.add(PasswordToken(token_hash=digest, user_id=user_id, purpose="reset", created_at=now, expires_at=now + timedelta(hours=1)))
        with pytest.raises(IntegrityError):
            session.commit()
