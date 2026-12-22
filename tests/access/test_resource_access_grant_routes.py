"""GET/PUT/DELETE /resources/{mfid}/access[/...] contract coverage."""
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.tables import AccessGroup, Resource, ResourceACL
from app.auth.permissions import AccessGroupType, PUBLIC_GROUP_NAME, PlatformRole, Role


@pytest.fixture
def world(make, db_engine):
    """ds_1, a dataset owned by a_owner, and a grantee with no access to it yet."""
    from app.services.users import identity_group_of

    owner = make.person("a_owner", unique_id="0000-0001-2345-6789")
    grantee = make.person("b_grantee", unique_id="0000-0002-3456-7890")
    make.dataset("ds", owner=owner, unique_id="ds_1")
    with Session(db_engine) as session:
        return SimpleNamespace(owner=owner, grantee=grantee, owner_group_id=identity_group_of(session, owner.id).id)


def test_list_resource_access_shows_canonical_grant(client, world, act_as):
    act_as(world.owner)

    resp = client.get("/resources/ds_1/access")
    assert resp.status_code == 200, resp.text
    grants = resp.json()
    assert len(grants) == 1
    assert grants[0] == {
        "principal_id": "0000-0001-2345-6789",
        "principal_type": "user",
        "permission": "owner",
        "kind": "users",
        "slug": "a_owner",
        "display_name": "A_owner Test",
        "capabilities": {"can_remove": False, "can_change_role": False, "assignable_roles": []},
    }


READ_ONLY = {"can_remove": False, "can_change_role": False, "assignable_roles": []}


def _publish(db_engine):
    from app.services.resources.access import set_public

    with Session(db_engine) as session:
        set_public(session, "ds_1", True)
        session.commit()


def test_each_grant_names_the_kind_that_changes_it(client, db_engine, make, world, act_as):
    make.project("p-1", owner=world.owner)
    _publish(db_engine)
    act_as(world.owner)
    for path in ("users/b_grantee", "projects/p-1"):
        assert client.put(f"/resources/ds_1/access/{path}", json={"permission": "viewer"}).status_code == 200

    grants = client.get("/resources/ds_1/access").json()
    assert sorted((g["principal_type"], g["kind"]) for g in grants) == [
        ("project", "projects"), ("public", None), ("user", "users"), ("user", "users"),
    ]
    for g in grants:
        if g["kind"] and g["permission"] != "owner":
            assert client.delete(f"/resources/ds_1/access/{g['kind']}/{g['principal_id']}").status_code == 200


def test_direct_viewer_reads_the_access_list_read_only(client, make, world, act_as):
    make.grant("ds_1", to=world.grantee)
    act_as(world.grantee)

    resp = client.get("/resources/ds_1/access")
    assert resp.status_code == 200, resp.text
    grants = {g["principal_id"]: g for g in resp.json()}
    assert set(grants) == {"0000-0001-2345-6789", "0000-0002-3456-7890"}
    assert all(g["capabilities"] == READ_ONLY for g in grants.values())


def test_project_member_reads_the_access_list(client, make, world, act_as):
    project = make.group("0proj00000000000000000000a", members=[(world.grantee, Role.VIEWER)], group_type=AccessGroupType.PROJECT)
    make.grant("ds_1", to=project)
    act_as(world.grantee)

    resp = client.get("/resources/ds_1/access")
    assert resp.status_code == 200, resp.text
    assert all(g["capabilities"] == READ_ONLY for g in resp.json())


def test_a_project_admin_may_remove_only_the_public_entry(client, make, world, act_as):
    mfid = make.project("p-1", owner=world.owner, members=[(world.grantee, Role.ADMIN)]).unique_id
    act_as(world.grantee)
    assert client.put(f"/resources/{mfid}/access/public").status_code == 200

    grants = client.get(f"/resources/{mfid}/access").json()
    assert {g["principal_type"]: g["capabilities"]["can_remove"] for g in grants} == {"project": False, "public": True}


def test_public_access_alone_does_not_reveal_the_access_list(client, db_engine, world, act_as):
    _publish(db_engine)
    act_as(world.grantee)

    assert client.get("/resources/ds_1/access").status_code == 403


def test_public_grant_is_listed_for_granted_viewers(client, db_engine, make, world, act_as):
    _publish(db_engine)
    make.grant("ds_1", to=world.grantee)
    act_as(world.grantee)

    resp = client.get("/resources/ds_1/access")
    assert resp.status_code == 200, resp.text
    public = [g for g in resp.json() if g["principal_type"] == "public"]
    assert public and public[0]["capabilities"] == READ_ONLY


def test_stranger_and_platform_contributor_cannot_read_the_access_list(client, world, act_as):
    act_as(world.grantee)
    assert client.get("/resources/ds_1/access").status_code == 403
    act_as(world.grantee, platform_role=PlatformRole.CONTRIBUTOR)
    assert client.get("/resources/ds_1/access").status_code == 403


def test_platform_admin_reads_the_access_list_only_when_elevated(client, world, act_as):
    act_as(world.grantee, platform_role=PlatformRole.ADMIN)
    assert client.get("/resources/ds_1/access", headers={"Crucible-Privilege-Mode": "normal"}).status_code == 403
    resp = client.get("/resources/ds_1/access", headers={"Crucible-Privilege-Mode": "elevated"})
    assert resp.status_code == 200, resp.text


def test_can_view_access_capability_follows_the_same_rule(db_engine, make, world):
    from dataclasses import replace

    from app.auth.authentication import load_principal
    from app.services.resources.capabilities import record_capabilities

    _publish(db_engine)
    make.grant("ds_1", to=world.grantee)
    stranger = make.person("stranger")
    with Session(db_engine) as session:
        def view(user, **fields):
            return record_capabilities(session, replace(load_principal(session, user.id), **fields), "dataset", "ds_1").can_view_access
        assert view(stranger) is False
        assert view(world.grantee) is True
        assert view(stranger, platform_role=PlatformRole.CONTRIBUTOR) is False
        assert view(stranger, platform_role=PlatformRole.ADMIN) is True


def test_viewer_still_cannot_change_access(client, make, world, act_as):
    make.grant("ds_1", to=world.grantee)
    act_as(world.grantee)

    assert client.put("/resources/ds_1/access/users/0000-0001-2345-6789", json={"permission": "viewer"}).status_code == 403
    assert client.delete("/resources/ds_1/access/users/0000-0002-3456-7890").status_code == 403
    assert client.put("/resources/ds_1/access/public").status_code == 403


def test_set_resource_access_grants_and_returns_permission(client, db_engine, world, act_as):
    act_as(world.owner)

    resp = client.put("/resources/ds_1/access/users/0000-0002-3456-7890",
                      json={"permission": "editor"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["permission"] == "editor"
    assert resp.json()["principal_id"] == "0000-0002-3456-7890"

    with Session(db_engine) as session:
        acl = session.exec(
            select(ResourceACL).where(ResourceACL.mfid == "ds_1",
                                      ResourceACL.accessgroup_id != world.owner_group_id)
        ).one()
        assert acl.permission == "editor"


def test_set_resource_access_rejects_owner_and_directs_to_transfer(client, db_engine, world, act_as):
    act_as(world.owner)

    resp = client.put(
        "/resources/ds_1/access/users/0000-0002-3456-7890",
        json={"permission": "owner"},
    )

    assert resp.status_code == 409
    assert "transfer_ownership" in resp.json()["detail"]
    with Session(db_engine) as session:
        grants = session.exec(select(ResourceACL).where(ResourceACL.mfid == "ds_1")).all()
        assert len(grants) == 1


def test_set_resource_access_refuses_to_change_existing_owner(client, db_engine, world, act_as):
    act_as(world.owner)

    resp = client.put(
        "/resources/ds_1/access/users/0000-0001-2345-6789",
        json={"permission": "admin"},
    )

    assert resp.status_code == 409
    assert "transfer_ownership" in resp.json()["detail"]
    with Session(db_engine) as session:
        owner_acl = session.exec(
            select(ResourceACL).where(
                ResourceACL.mfid == "ds_1",
                ResourceACL.accessgroup_id == world.owner_group_id,
            )
        ).one()
        assert owner_acl.permission == "owner"


def test_set_resource_access_authorizes_before_owner_validation(client, world, act_as):
    act_as(world.grantee)

    resp = client.put(
        "/resources/ds_1/access/users/0000-0002-3456-7890",
        json={"permission": "owner"},
    )

    assert resp.status_code == 403


def test_revoke_resource_access(client, db_engine, world, act_as):
    act_as(world.owner)
    client.put("/resources/ds_1/access/users/0000-0002-3456-7890", json={"permission": "editor"})

    resp = client.delete("/resources/ds_1/access/users/0000-0002-3456-7890")
    assert resp.status_code == 200, resp.text

    with Session(db_engine) as session:
        remaining = session.exec(select(ResourceACL).where(ResourceACL.mfid == "ds_1")).all()
        assert len(remaining) == 1  # only the owner's grant is left


def test_revoke_owner_access_is_refused(client, world, act_as):
    act_as(world.owner)

    resp = client.delete("/resources/ds_1/access/users/0000-0001-2345-6789")
    assert resp.status_code == 409


def test_revoke_authorizes_before_resolving_or_inspecting_target(client, make, world, act_as):
    make.person("c_nogrant", unique_id="0000-0003-4567-8901")
    make.grant("ds_1", to=world.grantee, role=Role.EDITOR)

    act_as(make.person("unauthorized"))
    targets = [
        "0000-0001-2345-6789",
        "0000-0002-3456-7890",
        "0000-0003-4567-8901",
        "0000-9999-9999-9999",
    ]
    for target in targets:
        resp = client.delete(f"/resources/ds_1/access/users/{target}")
        assert resp.status_code == 403


def test_publish_and_unpublish_resource(client, db_engine, world, act_as):
    act_as(world.owner)

    resp = client.put("/resources/ds_1/access/public")
    assert resp.status_code == 200, resp.text
    assert resp.json()["permission"] == "viewer"
    assert resp.json()["principal_type"] == "public"

    with Session(db_engine) as session:
        resource = session.exec(select(Resource).where(Resource.mfid == "ds_1")).one()
        assert resource.public is True
        public_acl = session.exec(
            select(ResourceACL)
            .join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id)
            .where(ResourceACL.mfid == "ds_1", AccessGroup.group_name == PUBLIC_GROUP_NAME)
        ).one()
        assert public_acl.permission == Role.VIEWER.db_value
        assert public_acl.read is True
        assert public_acl.write is False

    resp = client.put("/resources/ds_1/access/public")
    assert resp.status_code == 200, resp.text

    with Session(db_engine) as session:
        public_acls = session.exec(
            select(ResourceACL)
            .join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id)
            .where(ResourceACL.mfid == "ds_1", AccessGroup.group_name == PUBLIC_GROUP_NAME)
        ).all()
        assert len(public_acls) == 1

    resp = client.delete("/resources/ds_1/access/public")
    assert resp.status_code == 200, resp.text

    with Session(db_engine) as session:
        resource = session.exec(select(Resource).where(Resource.mfid == "ds_1")).one()
        assert resource.public is False
        public_acl = session.exec(
            select(ResourceACL)
            .join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id)
            .where(ResourceACL.mfid == "ds_1", AccessGroup.group_name == PUBLIC_GROUP_NAME)
        ).one_or_none()
        assert public_acl is None


def test_database_rejects_null_acl_permission(db_engine, world):
    with Session(db_engine) as session:
        public_group = session.exec(
            select(AccessGroup).where(AccessGroup.group_name == PUBLIC_GROUP_NAME)
        ).one()
        session.add(ResourceACL(
            mfid="ds_1",
            accessgroup_id=public_group.id,
            read=False,
            write=True,
            permission=None,
        ))
        with pytest.raises(IntegrityError):
            session.commit()


def test_database_rejects_multiple_owner_acls(db_engine, world):
    with Session(db_engine) as session:
        grantee_group = session.exec(
            select(AccessGroup).where(AccessGroup.group_name == "0000-0002-3456-7890")
        ).one()
        session.add(ResourceACL(
            mfid="ds_1",
            accessgroup_id=grantee_group.id,
            read=True,
            write=True,
            permission=Role.OWNER.db_value,
        ))
        with pytest.raises(IntegrityError):
            session.commit()


