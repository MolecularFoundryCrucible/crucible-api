import inspect
from datetime import datetime, timedelta, timezone

import pytest
from sqlmodel import Session, select

from app.auth.events import AuthEventType, record_event
from app.tables import AccessGroup, AuthEvent, LoginTransaction, User, UserIdentity
from app.services.users import generate_unique_username, provision_user
from app.utils.general import is_valid_mfid
from tests.people import provision_as
from tests.auth.test_hub_tokens import ORCID_PROVIDER

ORCID = "0000-0002-1825-0097"
MFID = "0tmnyhfztdwc1000w2kspzsnh0"


def person(session, unique_id=MFID, username="ada"):
    user = User(unique_id=unique_id, first_name="Ada", last_name="Lovelace", username=username)
    session.add(user)
    session.flush()
    return user


def test_record_event_writes_a_row_in_the_callers_transaction(db_engine):
    with Session(db_engine) as session:
        user = person(session)
        admin = person(session, "0tmnyhfztdwc1000w2kspzsnh1", "admin")
        record_event(session, AuthEventType.DISABLED, user=user, actor=admin, issuer="https://orcid.org", client_address="192.0.2.1")
        session.rollback()
    with Session(db_engine) as session:
        assert session.exec(select(AuthEvent)).all() == []
        user = person(session)
        admin = person(session, "0tmnyhfztdwc1000w2kspzsnh1", "admin")
        record_event(session, AuthEventType.DISABLED, user=user, actor=admin, issuer="https://orcid.org", client_address="192.0.2.1")
        session.commit()
        row = session.exec(select(AuthEvent)).one()
        assert (row.event, row.user_id, row.user_unique_id, row.actor_user_id, row.issuer, row.client_address) == ("disabled", user.id, MFID, admin.id, "https://orcid.org", "192.0.2.1")
        assert row.at is not None


def test_record_event_without_a_user_is_allowed(db_engine):
    with Session(db_engine) as session:
        record_event(session, AuthEventType.SIGN_IN_FAILED)
        session.commit()
        row = session.exec(select(AuthEvent)).one()
        assert row.user_id is None and row.user_unique_id is None


def test_auth_event_never_stores_secrets_by_signature():
    assert set(inspect.signature(record_event).parameters) == {"session", "event", "user", "actor", "issuer", "client_address", "client_id"}
    assert set(AuthEvent.model_fields) == {"id", "at", "event", "user_id", "user_unique_id", "actor_user_id", "issuer", "client_address", "client_id"}


def test_every_event_name_fits_the_column():
    assert AuthEventType.DISABLED.value == "disabled"
    assert all(len(event.value) <= 32 for event in AuthEventType)


def test_profile_orcid_is_the_linked_orcid(db_engine):
    with Session(db_engine) as session:
        user = person(session)
        session.add(UserIdentity(user_id=user.id, issuer="https://orcid.org", subject=ORCID))
        session.commit()
        assert user.profile_orcid == ORCID


def test_profile_orcid_ignores_an_orcid_shaped_unique_id(db_engine):
    with Session(db_engine) as session:
        assert person(session, unique_id=ORCID).profile_orcid is None


def test_profile_orcid_ignores_other_issuers(db_engine):
    with Session(db_engine) as session:
        user = person(session)
        session.add(UserIdentity(user_id=user.id, issuer="https://login.example.org", subject=ORCID))
        session.commit()
        assert user.profile_orcid is None


@pytest.mark.parametrize("first_name,last_name,given", [("Ada", "Lovelace", None), ("Ada", "Lovelace", ""), ("", "", None)])
def test_provision_generates_a_username_when_none_is_given(db_engine, first_name, last_name, given):
    with Session(db_engine) as session:
        user = provision_as(session, MFID, first_name=first_name, last_name=last_name, email=None, username=given)
        assert user.username


def test_provision_keeps_a_given_username(db_engine):
    with Session(db_engine) as session:
        assert provision_as(session, MFID, first_name="Ada", last_name="Lovelace", email=None, username="countess").username == "countess"


def test_provision_avoids_a_taken_username(db_engine):
    with Session(db_engine) as session:
        first = provision_as(session, MFID, first_name="Ada", last_name="Lovelace", email=None, username=None)
        second = provision_as(session, "0tmnyhfztdwc1000w2kspzsnh1", first_name="Ada", last_name="Lovelace", email=None, username=None)
        assert first.username != second.username


def test_provision_assigns_an_mfid_and_links_the_orcid(db_engine):
    with Session(db_engine) as session:
        user = provision_user(session, first_name="Ada", last_name="L", email=None, username=None, orcid=ORCID)
        session.commit()
        assert is_valid_mfid(user.unique_id)
        assert user.profile_orcid == ORCID


def test_provision_reuses_an_existing_identity_group(db_engine):
    with Session(db_engine) as session:
        session.add(AccessGroup(group_name=ORCID, group_type="identity"))
        session.commit()
        provision_as(session, ORCID, first_name="Ada", last_name="L", email=None, username=None)
        session.commit()
        assert len(session.exec(select(AccessGroup).where(AccessGroup.group_name == ORCID)).all()) == 1


def orcid_person(session, **fields):
    user = User(unique_id=MFID, **fields)
    session.add(user)
    session.flush()
    session.add(UserIdentity(user_id=user.id, issuer=ORCID_PROVIDER.issuer, subject=ORCID))
    session.commit()


def login_record(state="s"):
    now = datetime.now(timezone.utc)
    return LoginTransaction(state_hash=state, browser_secret_hash="b", client_id="crucible-hub", callback_uri="https://hub.example/cb", hub_state="h" * 16, code_challenge="c" * 43, nonce="n", created_at=now, expires_at=now + timedelta(minutes=10))


def test_new_person_from_hub_sign_in_gets_a_username_and_identity_group(db_engine):
    from app.auth.sign_in import resolve_sign_in

    with Session(db_engine) as session, session.begin():
        resolve_sign_in(session, ORCID_PROVIDER.issuer, ORCID, "Ada", "Lovelace", registration=ORCID_PROVIDER.registration)
    with Session(db_engine) as session:
        user = session.exec(select(User)).one()
        assert is_valid_mfid(user.unique_id)
        assert user.profile_orcid == ORCID
        assert user.username == generate_unique_username(session, "Ada", "Lovelace").removesuffix("_2")
        assert session.exec(select(AccessGroup.group_type).where(AccessGroup.group_name == user.unique_id)).one() == "identity"


def test_existing_person_from_hub_sign_in_keeps_their_username(db_engine):
    from app.auth.login_transactions import create_handoff_code

    with Session(db_engine) as session:
        orcid_person(session, first_name="Ada", last_name="Lovelace", username="countess")
    create_handoff_code(db_engine, login_record(), ORCID_PROVIDER, ORCID, "Ada", "Lovelace")
    with Session(db_engine) as session:
        assert session.exec(select(User)).one().username == "countess"


def test_existing_person_from_hub_sign_in_only_fills_empty_names(db_engine):
    from app.auth.login_transactions import create_handoff_code

    with Session(db_engine) as session:
        orcid_person(session, first_name="Kept", last_name="")
    create_handoff_code(db_engine, login_record(), ORCID_PROVIDER, ORCID, "Ada", "Lovelace")
    with Session(db_engine) as session:
        user = session.exec(select(User)).one()
        assert (user.first_name, user.last_name) == ("Kept", "Lovelace")
