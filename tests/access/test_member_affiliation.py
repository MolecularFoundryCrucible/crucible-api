import pytest

from app.auth.permissions import PlatformRole, Role

ME, BOB = "0000-0007-0000-0001", "0000-0007-0000-0003"


@pytest.fixture
def records(make, act_as):
    me, bob, carol = make.person("me", unique_id=ME), make.person("bob", unique_id=BOB), make.person("carol")
    project = make.group("my-project", members=[(me, Role.EDITOR)])
    for mfid, owner in (("public-only", bob), ("public-and-project", carol), ("private-project", bob), ("private-mine", me), ("private-other", carol)):
        make.dataset(mfid, owner=owner, public=mfid.startswith("public"), unique_id=mfid)
        make.sample(mfid, owner=owner, public=mfid.startswith("public"), unique_id=f"s-{mfid}")
        if mfid.endswith("project"):
            make.grant(mfid, to=project, role=Role.ADMIN)
            make.grant(f"s-{mfid}", to=project, role=Role.ADMIN)
    act_as(me)


def _mfids(client, path, params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    return sorted(item["unique_id"] for item in response.json()["items"])


@pytest.mark.parametrize("kind, path, prefix", [("datasets", "/datasets", ""), ("samples", "/samples", "s-")])
def test_member_excludes_records_visible_only_because_public(client, records, kind, path, prefix):
    every = [f"{prefix}{m}" for m in ("private-mine", "private-project", "public-and-project", "public-only")]
    assert _mfids(client, path, {}) == every
    assert _mfids(client, path, {"affiliation": "member"}) == [f"{prefix}{m}" for m in ("private-mine", "private-project", "public-and-project")]
    assert _mfids(client, path, [("affiliation", "member"), ("visibility", "public")]) == [f"{prefix}public-and-project"]
    assert _mfids(client, path, [("affiliation", "owner"), ("affiliation", "member")]) == _mfids(client, path, {"affiliation": "member"})


def test_member_counts_only_own_grants_for_platform_admins(client, make, act_as, records):
    act_as(make.person("admin", platform_role=PlatformRole.ADMIN))
    assert len(_mfids(client, "/datasets", {})) == 5
    assert _mfids(client, "/datasets", {"affiliation": "member"}) == []


def test_member_applies_to_facets(client, records):
    def counted(params):
        response = client.get("/datasets/facets", params={"field": "measurement", **params})
        assert response.status_code == 200, response.text
        return sum(item["count"] for item in response.json()["items"])
    assert (counted({}), counted({"affiliation": "member"})) == (4, 3)


def test_projects_keep_owner_only_affiliation(client, records):
    assert client.get("/projects", params={"affiliation": "member"}).status_code == 422


@pytest.mark.parametrize("path, prefix", [("/datasets", ""), ("/samples", "s-")])
def test_affiliation_narrows_an_exact_owner_filter(client, records, path, prefix):
    assert _mfids(client, path, {"owner_id": BOB}) == [f"{prefix}private-project", f"{prefix}public-only"]
    assert _mfids(client, path, {"affiliation": "member", "owner_id": BOB}) == [f"{prefix}private-project"]
    assert _mfids(client, path, {"affiliation": "member", "owner_id": ME}) == [f"{prefix}private-mine"]
    assert _mfids(client, path, {"affiliation": "owner", "owner_id": BOB}) == []
    facets = client.get(f"{path}/facets", params={"field": "owner", "affiliation": "member", "owner_id": BOB})
    assert facets.status_code == 200, facets.text
    assert [(item["value"], item["count"]) for item in facets.json()["items"]] == [(BOB, 1)]

