import pytest
from sqlmodel import Session, select

from app.tables import AccessGroup, ResourceACL, User
from app.auth.permissions import PlatformRole, Role


TARGET_ID = "0000-0001-1111-1111"
OTHER_ID = "0000-0002-2222-2222"


@pytest.fixture
def world(make):
    target = make.person("target-user", unique_id=TARGET_ID, email="target@example.com")
    other = make.person("other-user", unique_id=OTHER_ID, email="other@example.com")
    owner = make.person("owner", email="owner@example.com")
    groups = {}
    for name, person in (("target", target), ("other", other)):
        groups[name] = make.group(f"{name}-access", members=[(person, Role.VIEWER)])
        make.grant(make.dataset(f"{name} dataset", owner=owner, unique_id=f"ds_{name}_access").unique_id, to=groups[name])
        make.grant(make.sample(f"{name} sample", owner=owner, unique_id=f"sm_{name}_access").unique_id, to=groups[name])
    return dict(target=target, other=other, owner=owner, target_group=groups["target"], other_group=groups["other"])


@pytest.fixture
def add_project(db_engine, make, world):
    """A project of owner's with target as a viewer; returns its mfid and group."""
    def add(slug):
        project = make.project(slug, owner=world["owner"], members=[(world["target"], Role.VIEWER)])
        with Session(db_engine) as session:
            return project.unique_id, session.exec(select(AccessGroup).where(AccessGroup.group_name == project.unique_id)).one()
    return add


def test_platform_admin_can_list_resources_accessible_to_another_user(client, world, auth_as):
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    datasets = client.get("/datasets", params={"accessible_to_user": "target-user"})
    samples = client.get("/samples", params={"accessible_to_user": "target@example.com"})

    assert datasets.status_code == 200, datasets.text
    assert samples.status_code == 200, samples.text
    assert [item["unique_id"] for item in datasets.json()["items"]] == ["ds_target_access"]
    assert [item["unique_id"] for item in samples.json()["items"]] == ["sm_target_access"]


def test_service_account_can_list_resources_accessible_to_another_user(client, world, make, act_as):
    act_as(make.service_account())

    datasets = client.get("/datasets", params={"accessible_to_user": "target-user"})
    samples = client.get("/samples", params={"accessible_to_user": TARGET_ID})

    assert datasets.status_code == 200, datasets.text
    assert samples.status_code == 200, samples.text
    assert [item["unique_id"] for item in datasets.json()["items"]] == ["ds_target_access"]
    assert [item["unique_id"] for item in samples.json()["items"]] == ["sm_target_access"]


def test_service_account_can_list_another_users_projects(client, world, make, add_project, act_as):
    project_mfid, _ = add_project("target-project")
    act_as(make.service_account())

    response = client.get("/projects", params={"accessible_to_user": "target@example.com"})

    assert response.status_code == 200, response.text
    assert [item["unique_id"] for item in response.json()["items"]] == [project_mfid]


def test_user_can_explicitly_filter_to_self(client, world, act_as):
    act_as(world["target"])

    response = client.get("/datasets", params={"accessible_to_user": "target-user"})

    assert response.status_code == 200, response.text
    assert [item["unique_id"] for item in response.json()["items"]] == ["ds_target_access"]


def test_user_cannot_inspect_another_users_access(client, world, act_as):
    act_as(world["other"])

    response = client.get("/datasets", params={"accessible_to_user": "target-user"})

    assert response.status_code == 403, response.text


def test_repeated_user_selectors_intersect_effective_access(client, world, make, auth_as):
    shared = make.dataset("shared users", owner=world["owner"], unique_id="ds_shared_users")
    make.grant(shared.unique_id, to=world["target_group"])
    make.grant(shared.unique_id, to=world["other_group"])
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/datasets", params=[
        ("accessible_to_user", "target-user"),
        ("accessible_to_user", "other-user"),
    ])

    assert response.status_code == 200, response.text
    assert [item["unique_id"] for item in response.json()["items"]] == ["ds_shared_users"]


def test_repeated_project_selectors_intersect_direct_access(client, world, make, add_project, act_as):
    _, project_x_group = add_project("project-x")
    project_y_mfid, project_y_group = add_project("project-y")
    shared = make.dataset("shared projects", owner=world["owner"], unique_id="ds_shared_projects")
    make.grant(shared.unique_id, to=project_x_group)
    make.grant(shared.unique_id, to=project_y_group)
    act_as(world["target"])

    response = client.get("/datasets", params=[
        ("accessible_to_project", "project-x"),
        ("accessible_to_project", project_y_mfid),
    ])

    assert response.status_code == 200, response.text
    assert [item["unique_id"] for item in response.json()["items"]] == ["ds_shared_projects"]


def test_project_selector_filters_project_collection_and_preserves_redaction(client, world, make, add_project, act_as):
    _, project_x_group = add_project("project-x")
    project_y_mfid, _ = add_project("project-y")
    make.grant(project_y_mfid, to=project_x_group)
    act_as(world["target"])

    response = client.get("/projects", params={"accessible_to_project": "project-x"})

    assert response.status_code == 200, response.text
    assert {item["project_id"] for item in response.json()["items"]} == {"project-x", "project-y"}
    assert all("email" not in item["lead"] for item in response.json()["items"])


def test_project_selector_requires_membership_or_platform_admin(client, world, add_project, act_as):
    add_project("project-x")
    act_as(world["other"])

    response = client.get("/datasets", params={"accessible_to_project": "project-x"})

    assert response.status_code == 403, response.text


def test_access_selectors_are_limited(client, world, act_as):
    act_as(world["target"])

    response = client.get(
        "/datasets",
        params=[("accessible_to_user", TARGET_ID)] * 11,
    )

    assert response.status_code == 422, response.text


def test_dataset_access_reports_effective_role_capped_by_group_standing(client, db_engine, world, auth_as):
    with Session(db_engine) as session:
        acl = session.get(ResourceACL, ("ds_target_access", world["target_group"].id))
        acl.permission = Role.ADMIN.db_value
        acl.write = True
        session.commit()
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/users/target-user/datasets/ds_target_access")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "resource_mfid": "ds_target_access",
        "user_id": TARGET_ID,
        "effective_access": "viewer",
    }


def test_dataset_access_reports_none_for_unreachable_dataset(client, world, auth_as):
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/users/target-user/datasets/ds_other_access")

    assert response.status_code == 200, response.text
    assert response.json()["effective_access"] == "none"


def test_dataset_access_reports_platform_admin_bypass(client, db_engine, world, auth_as):
    with Session(db_engine) as session:
        session.get(User, world["target"].id).platform_role = PlatformRole.ADMIN.value
        session.commit()
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/users/target-user/datasets/ds_other_access")

    assert response.status_code == 200, response.text
    assert response.json()["effective_access"] == "platform_admin"


def test_dataset_access_reports_service_account_contributor_ceiling(client, db_engine, world, auth_as):
    with Session(db_engine) as session:
        target = session.get(User, world["target"].id)
        target.is_service_account = True
        target.platform_role = PlatformRole.CONTRIBUTOR.value
        session.commit()
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/users/target-user/datasets/ds_target_access")

    assert response.status_code == 200, response.text
    assert response.json()["effective_access"] == "contributor"


def test_dataset_access_reports_a_grant_above_the_platform_role(client, db_engine, world, act_as):
    with Session(db_engine) as session:
        session.get(User, world["owner"].id).platform_role = PlatformRole.CONTRIBUTOR.value
        session.commit()
    act_as(world["owner"])

    response = client.get("/users/owner/datasets/ds_target_access")

    assert response.status_code == 200, response.text
    assert response.json()["effective_access"] == "owner"


def test_dataset_access_returns_404_for_missing_dataset(client, world, auth_as):
    auth_as("platform-admin", platform_role=PlatformRole.ADMIN)

    response = client.get("/users/target-user/datasets/missing")

    assert response.status_code == 404, response.text
