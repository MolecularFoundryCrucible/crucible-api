import pytest
from sqlmodel import Session

from app.tables import Dataset, Resource, ResourceACL
from app.auth.permissions import PlatformRole, Role
from tests.worlds.projects import ALICE, CONTRIBUTOR, EDITOR, OWNER, STRANGER

ROLES = ("viewer", "contributor", "editor", "admin")
CALLERS = {
    "owner": (OWNER, {}),
    "admin": (ALICE, {}),
    "editor": (EDITOR, {}),
    "contributor": (CONTRIBUTOR, {}),
    "platform admin": (STRANGER, {"platform_role": PlatformRole.ADMIN}),
    "service account": (EDITOR, {"is_service_account": True}),
}


@pytest.fixture
def project(act, team_projects):  # noqa: F811
    assert act(OWNER).post(f"/projects/films/users/{ALICE}", params={"role": "admin"}).status_code == 200
    return act


@pytest.mark.parametrize("name", list(CALLERS))
@pytest.mark.parametrize("target", [OWNER, ALICE, EDITOR, CONTRIBUTOR])
def test_capabilities_match_what_the_routes_allow(project, name, target):
    orcid, kwargs = CALLERS[name]
    as_caller = lambda: project(orcid, **kwargs)  # noqa: E731
    as_platform_admin = lambda: project(STRANGER, platform_role=PlatformRole.ADMIN)  # noqa: E731

    client = as_caller()
    listing = client.get("/projects/films/users")
    assert listing.status_code == 200, listing.text
    entry = next(member for member in listing.json()["items"] if member["unique_id"] == target)
    capabilities, current = entry["capabilities"], entry["role"]

    accepted = []
    for role in ROLES:
        if role == current:
            continue
        client = as_caller()
        if client.patch(f"/projects/films/users/{target}", params={"role": role}).status_code == 200:
            accepted.append(role)
            assert as_platform_admin().patch(f"/projects/films/users/{target}", params={"role": current}).status_code == 200
    assert sorted(accepted) == sorted(set(capabilities["assignable_roles"]) - {current})
    assert capabilities["can_change_role"] == bool(accepted)

    removed = as_caller().delete(f"/projects/films/users/{target}").status_code == 200
    assert capabilities["can_remove"] == removed


@pytest.fixture
def shared_dataset(make, team, team_projects, db_engine):  # noqa: F811
    with Session(db_engine) as session:
        session.add_all([Resource(mfid="ds-shared", resource_type="dataset"), Dataset(unique_id="ds-shared", dataset_name="d", project_mfid=team_projects["films"][1])])
        for (group, _), permission in ((team_projects["films"], "admin"), (team_projects["bulk"], "viewer")):
            session.add(ResourceACL(mfid="ds-shared", accessgroup_id=group, read=True, write=True, permission=permission))
        session.commit()
    make.grant("ds-shared", to=team[ALICE], role=Role.EDITOR)
    return "ds-shared"


@pytest.mark.parametrize("name", ["owner", "editor", "platform admin", "service account"])
def test_grant_capabilities_match_what_the_routes_allow(act, shared_dataset, name):  # noqa: F811
    orcid, kwargs = CALLERS[name]
    caller = lambda: act(orcid, **kwargs)  # noqa: E731
    restorer = lambda: act(STRANGER, platform_role=PlatformRole.ADMIN)  # noqa: E731
    caller_listing = caller().get(f"/resources/{shared_dataset}/access")
    if caller_listing.status_code != 200:
        assert name in ("editor", "service account")
        return
    grants = caller_listing.json()
    assert {grant["principal_type"] for grant in grants} >= {"user", "project"}
    for grant in grants:
        if grant["principal_type"] == "user":
            path = f"users/{grant['principal_id']}"
        else:
            path = f"projects/{grant['slug']}"
        current = grant["permission"]
        accepted = []
        for role in ROLES:
            if role == current:
                continue
            if caller().put(f"/resources/{shared_dataset}/access/{path}", json={"permission": role}).status_code == 200:
                accepted.append(role)
                restorer().put(f"/resources/{shared_dataset}/access/{path}", json={"permission": current})
        assert sorted(accepted) == sorted(set(grant["capabilities"]["assignable_roles"]) - {current}), grant
        removed = caller().delete(f"/resources/{shared_dataset}/access/{path}").status_code == 200
        assert grant["capabilities"]["can_remove"] == removed, grant
        if removed:
            restorer().put(f"/resources/{shared_dataset}/access/{path}", json={"permission": current})
