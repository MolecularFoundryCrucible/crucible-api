"""Instrument record maintainers, their visibility, and the maintainer affiliation filter."""

import pytest
from sqlmodel import Session

from app.auth.permissions import PlatformRole
from app.services.resources.access import set_public

OWNER = "0000-0001-0000-0001"
EDITOR = "0000-0001-0000-0002"
ADMIN = "0000-0001-0000-0003"
STRANGER = "0000-0001-0000-0004"
SA = "0sa0000000000000000000000a"


@pytest.fixture
def people(make):
    named = {"olive": OWNER, "eddie": EDITOR, "adam": ADMIN, "stan": STRANGER}
    return {uid: make.person(name, unique_id=uid) for name, uid in named.items()} | {SA: make.service_account(unique_id=SA, platform_role=PlatformRole.NONE)}


@pytest.fixture
def sign_in(act_as, people):
    return lambda user_id: act_as(people[user_id])


@pytest.fixture
def mfid(client, make, people, sign_in):
    """OWNER's instrument xrd-1 with EDITOR and ADMIN as members and SA bound; OWNER is signed in."""
    mfid = make.instrument("xrd-1", owner=people[OWNER]).unique_id
    sign_in(OWNER)
    assert client.post(f"/instruments/{mfid}/users/{EDITOR}", params={"role": "editor"}).status_code == 200
    assert client.post(f"/instruments/{mfid}/users/{ADMIN}", params={"role": "admin"}).status_code == 200
    assert client.post(f"/instruments/{mfid}/service_accounts/{SA}").status_code == 200
    return mfid


def _publish(db_engine, mfid):
    with Session(db_engine) as session:
        set_public(session, mfid, True)
        session.commit()


def _member_roles(body):
    return {(m["unique_id"], m["role"]) for m in body["members"]}


EXPECTED_MEMBERS = {
    (OWNER, "owner"),
    (ADMIN, "admin"),
    (EDITOR, "editor"),
}


class TestIncludeMembers:
    def test_every_role_holder_sees_the_maintainers(self, client, mfid, sign_in):
        for user_id in (OWNER, ADMIN, EDITOR):
            sign_in(user_id)
            resp = client.get(f"/instruments/{mfid}", params={"include_members": True})
            assert resp.status_code == 200, resp.text
            assert _member_roles(resp.json()) == EXPECTED_MEMBERS

    def test_operator_group_and_bound_service_accounts_are_not_members(self, client, mfid, sign_in):
        sign_in(OWNER)
        members = client.get(f"/instruments/{mfid}", params={"include_members": True}).json()["members"]
        assert not any(m["is_service_account"] for m in members)
        assert SA not in {m["unique_id"] for m in members}

    def test_caller_without_a_role_gets_no_members(self, client, mfid, sign_in):
        sign_in(STRANGER)
        resp = client.get(f"/instruments/{mfid}", params={"include_members": True})
        assert resp.status_code == 200
        assert resp.json()["members"] is None

    def test_bound_service_account_gets_no_members(self, client, mfid, sign_in):
        sign_in(SA)
        assert client.get(f"/instruments/{mfid}", params={"include_members": True}).json()["members"] is None

    def test_public_access_alone_does_not_reveal_members(self, client, db_engine, mfid, sign_in):
        _publish(db_engine, mfid)
        sign_in(STRANGER)
        assert client.get(f"/instruments/{mfid}", params={"include_members": True}).json()["members"] is None

    def test_platform_admin_sees_members(self, client, make, act_as, mfid):
        act_as(make.person("padmin", platform_role=PlatformRole.ADMIN))
        assert _member_roles(client.get(f"/instruments/{mfid}", params={"include_members": True}).json()) == EXPECTED_MEMBERS

    def test_members_are_omitted_by_default(self, client, mfid, sign_in):
        sign_in(OWNER)
        assert client.get(f"/instruments/{mfid}").json()["members"] is None

    def test_generic_resource_detail_does_not_expand_members(self, client, mfid, sign_in):
        sign_in(OWNER)
        assert client.get(f"/resources/{mfid}").json()["members"] is None

    def test_exact_slug_lookup_includes_members(self, client, mfid, sign_in):
        sign_in(EDITOR)
        resp = client.get("/instruments", params={"instrument_id": "xrd-1", "include_members": True})
        assert resp.status_code == 200, resp.text
        assert _member_roles(resp.json()["items"][0]) == EXPECTED_MEMBERS

    def test_collection_include_members_requires_exact_slug(self, client, mfid):
        assert client.get("/instruments", params={"include_members": True}).status_code == 422


class TestOperatorList:
    def test_role_holders_see_operators_and_only_admins_may_remove(self, client, mfid, sign_in):
        for user_id, can_remove in ((OWNER, True), (ADMIN, True), (EDITOR, False)):
            sign_in(user_id)
            resp = client.get(f"/instruments/{mfid}/service_accounts")
            assert resp.status_code == 200, resp.text
            operators = resp.json()
            assert [o["unique_id"] for o in operators] == [SA]
            assert operators[0]["capabilities"] == {"can_remove": can_remove, "can_change_role": False, "assignable_roles": []}

    def test_stranger_and_public_only_callers_cannot_see_operators(self, client, db_engine, mfid, sign_in):
        sign_in(STRANGER)
        assert client.get(f"/instruments/{mfid}/service_accounts").status_code == 403
        _publish(db_engine, mfid)
        assert client.get(f"/instruments/{mfid}/service_accounts").status_code == 403

    def test_editor_can_change_the_status(self, client, mfid, sign_in):
        sign_in(EDITOR)
        assert client.get(f"/instruments/{mfid}").json()["capabilities"]["can_change_status"] is True
        resp = client.post(f"/instruments/{mfid}/status", params={"status": "maintenance"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "maintenance"

    def test_editor_still_cannot_bind_or_unbind(self, client, mfid, sign_in):
        sign_in(EDITOR)
        assert client.post(f"/instruments/{mfid}/service_accounts/{SA}").status_code == 403
        assert client.delete(f"/instruments/{mfid}/service_accounts/{SA}").status_code == 403

    def test_bind_response_carries_admin_capabilities(self, client, mfid, sign_in):
        sign_in(OWNER)
        operators = client.post(f"/instruments/{mfid}/service_accounts/{SA}").json()
        assert operators[0]["capabilities"]["can_remove"] is True


class TestMaintainerAffiliation:
    def test_maintainer_matches_editor_and_admin_grants(self, client, make, people, mfid, sign_in):
        make.instrument("sem-1", owner=people[OWNER])
        for user_id in (EDITOR, ADMIN):
            sign_in(user_id)
            items = client.get("/instruments", params={"affiliation": "maintainer"}).json()["items"]
            assert [i["unique_id"] for i in items] == [mfid]

    def test_owner_is_not_a_maintainer(self, client, mfid, sign_in):
        sign_in(OWNER)
        assert client.get("/instruments", params={"affiliation": "maintainer"}).json()["items"] == []

    def test_owner_and_maintainer_combine_with_or(self, client, make, people, mfid, sign_in):
        own = make.instrument("sem-1", owner=people[EDITOR]).unique_id
        sign_in(EDITOR)
        items = client.get("/instruments", params=[("affiliation", "owner"), ("affiliation", "maintainer")]).json()["items"]
        assert {i["unique_id"] for i in items} == {mfid, own}

    def test_member_affiliation_matches_any_role(self, client, mfid, sign_in):
        assert client.post(f"/instruments/{mfid}/users/{STRANGER}", params={"role": "viewer"}).status_code == 200
        for user_id in (OWNER, ADMIN, EDITOR, STRANGER):
            sign_in(user_id)
            items = client.get("/instruments", params={"affiliation": "member"}).json()["items"]
            assert [i["unique_id"] for i in items] == [mfid]


def test_everyone_reads_the_metadata_but_only_members_the_settings(client, db_engine, mfid, sign_in):
    assert client.post(f"/resources/{mfid}/metadata", json={"voltage": 300}).status_code == 200
    sign_in(STRANGER)
    assert client.get(f"/resources/{mfid}/metadata").json()["scientific_metadata"] == {"voltage": 300}
    _publish(db_engine, mfid)
    assert client.get(f"/instruments/{mfid}/settings").status_code == 403
