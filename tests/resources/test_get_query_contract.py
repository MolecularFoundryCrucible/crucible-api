from datetime import datetime

from sqlalchemy import update
from sqlmodel import Session

from app.tables import (
    AccessGroup,
    AssociatedFile,
    Dataset,
    Instrument,
    Project,
    Resource,
    ResourceACL,
    Sample,
    User,
    UserAccessGroupLink,
)
from app.auth.permissions import AccessGroupType, Role
from app.models.query_params import DatasetSort
from tests.instrument_members_seed import seed_instrument_members
from tests.people import user_id_or_none


ALICE = "0000-0001-1111-1111"
BOB = "0000-0002-2222-2222"


def _dt(value):
    return datetime.fromisoformat(value) if value is not None else None


def _seed_owned_resources(db_engine):
    with Session(db_engine) as session:
        alice = User(unique_id=ALICE, first_name="Alice", last_name="Owner", email="alice@example.com")
        bob = User(unique_id=BOB, first_name="Bob", last_name="Owner", email="bob@example.com")
        alice_group = AccessGroup(group_name=ALICE, group_type=AccessGroupType.IDENTITY.value)
        bob_group = AccessGroup(group_name=BOB, group_type=AccessGroupType.IDENTITY.value)
        session.add_all([alice, bob, alice_group, bob_group])
        session.commit()
        session.refresh(alice)
        session.refresh(bob)
        session.refresh(alice_group)
        session.refresh(bob_group)
        session.add_all([
            UserAccessGroupLink(user_id=alice.id, accessgroup_id=alice_group.id, role=Role.OWNER.db_value),
            UserAccessGroupLink(user_id=bob.id, accessgroup_id=bob_group.id, role=Role.OWNER.db_value),
        ])

        alice_project = Project(project_id="alice-project", organization="LBNL")
        bob_project = Project(project_id="bob-project", organization="LBNL")
        session.add_all([alice_project, bob_project])
        session.commit()
        session.refresh(alice_project)
        session.refresh(bob_project)
        alice_project_group = AccessGroup(group_name=alice_project.unique_id, group_type=AccessGroupType.PROJECT.value)
        bob_project_group = AccessGroup(group_name=bob_project.unique_id, group_type=AccessGroupType.PROJECT.value)
        session.add_all([alice_project_group, bob_project_group])
        session.commit()
        session.refresh(alice_project_group)
        session.refresh(bob_project_group)
        session.add_all([
            UserAccessGroupLink(user_id=alice.id, accessgroup_id=alice_project_group.id, role=Role.OWNER.db_value),
            UserAccessGroupLink(user_id=bob.id, accessgroup_id=bob_project_group.id, role=Role.OWNER.db_value),
            UserAccessGroupLink(user_id=alice.id, accessgroup_id=bob_project_group.id, role=Role.VIEWER.db_value),
        ])

        resources = [
            Dataset(unique_id="dataset-alice", dataset_name="Owned search dataset", owner_orcid=ALICE, owner_user_id=user_id_or_none(session, ALICE)),
            Dataset(unique_id="dataset-bob", dataset_name="Shared search dataset", owner_orcid=BOB, owner_user_id=user_id_or_none(session, BOB)),
            Sample(unique_id="sample-alice", sample_name="Owned search sample", owner_orcid=ALICE, owner_user_id=user_id_or_none(session, ALICE)),
            Sample(unique_id="sample-bob", sample_name="Shared search sample", owner_orcid=BOB, owner_user_id=user_id_or_none(session, BOB)),
            Instrument(unique_id="instrument-alice", instrument_id="alice-inst", instrument_name="Owned search instrument", owner=ALICE, owner_user_id=alice.id, location="A"),
            Instrument(unique_id="instrument-bob", instrument_id="bob-inst", instrument_name="Shared search instrument", owner=BOB, owner_user_id=bob.id, location="B"),
        ]
        session.add_all(resources)
        session.add_all([
            Resource(mfid="dataset-alice", resource_type="dataset", creation_time=_dt("2026-01-01T00:00:00+00:00"), modification_time=_dt("2026-01-01T00:00:00+00:00")),
            Resource(mfid="dataset-bob", resource_type="dataset", creation_time=_dt("2026-01-02T00:00:00+00:00"), modification_time=_dt("2026-01-02T00:00:00+00:00")),
            Resource(mfid="sample-alice", resource_type="sample", creation_time=_dt("2026-01-01T00:00:00+00:00"), modification_time=_dt("2026-01-20T00:00:00+00:00")),
            Resource(mfid="sample-bob", resource_type="sample", creation_time=_dt("2026-01-02T00:00:00+00:00"), modification_time=_dt("2026-02-01T00:00:00+00:00")),
            Resource(mfid="instrument-alice", resource_type="instrument", creation_time=_dt("2026-01-01T00:00:00+00:00")),
            Resource(mfid="instrument-bob", resource_type="instrument", creation_time=_dt("2026-01-02T00:00:00+00:00")),
            Resource(mfid=alice_project.unique_id, resource_type="project"),
            Resource(mfid=bob_project.unique_id, resource_type="project"),
        ])
        session.add_all([
            ResourceACL(mfid="dataset-alice", accessgroup_id=alice_group.id, read=True, write=True, permission=Role.OWNER.db_value),
            ResourceACL(mfid="dataset-bob", accessgroup_id=bob_group.id, read=True, write=True, permission=Role.OWNER.db_value),
            ResourceACL(mfid="dataset-bob", accessgroup_id=alice_group.id, read=True, write=False, permission=Role.VIEWER.db_value),
            ResourceACL(mfid="sample-alice", accessgroup_id=alice_group.id, read=True, write=True, permission=Role.OWNER.db_value),
            ResourceACL(mfid="sample-bob", accessgroup_id=bob_group.id, read=True, write=True, permission=Role.OWNER.db_value),
            ResourceACL(mfid="sample-bob", accessgroup_id=alice_group.id, read=True, write=False, permission=Role.VIEWER.db_value),
            ResourceACL(mfid=alice_project.unique_id, accessgroup_id=alice_project_group.id, read=True, write=True, permission=Role.OWNER.db_value),
            ResourceACL(mfid=bob_project.unique_id, accessgroup_id=bob_project_group.id, read=True, write=True, permission=Role.OWNER.db_value),
        ])
        session.commit()
        seed_instrument_members(session, "instrument-alice", {ALICE: Role.OWNER})
        seed_instrument_members(session, "instrument-bob", {BOB: Role.OWNER, ALICE: Role.VIEWER})
        session.commit()
        return alice_group.id


def _seed_sortable_datasets(db_engine, group_id):
    rows = [
        ("sort-d", "beta", "2026-01-04T00:00:00+00:00", "2026-01-04T00:00:00+00:00"),
        ("sort-c", "Alpha", "2026-01-03T00:00:00+00:00", "2026-02-01T00:00:00+00:00"),
        ("sort-b", "alpha", "2026-01-02T00:00:00+00:00", "2026-01-20T00:00:00+00:00"),
        ("sort-a", None, "2026-01-05T00:00:00+00:00", "2026-03-01T00:00:00+00:00"),
    ]
    with Session(db_engine) as session:
        # Written in time order: on PostgreSQL a trigger stamps both times with the time of the write.
        for unique_id, name, created, updated in sorted(rows, key=lambda row: row[2]):
            session.add(Dataset(unique_id=unique_id, dataset_name=name, owner_orcid=ALICE, owner_user_id=user_id_or_none(session, ALICE)))
            session.add(Resource(mfid=unique_id, resource_type="dataset", creation_time=_dt(created), modification_time=_dt(updated)))
            session.add(ResourceACL(mfid=unique_id, accessgroup_id=group_id, read=True, write=True, permission=Role.OWNER.db_value))
            session.commit()
        for unique_id, _, _, updated in sorted(rows, key=lambda row: row[3]):
            session.exec(update(Resource).where(Resource.mfid == unique_id).values(modification_time=_dt(updated)))
            session.commit()
        session.exec(update(Dataset).where(Dataset.unique_id == "sort-a").values(dataset_name=None))
        session.commit()


def _ids(response):
    return [item["unique_id"] for item in response.json()["items"]]


def test_affiliation_owner_filters_all_resource_collections(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    expected = {
        "/datasets": ["dataset-alice"],
        "/samples": ["sample-alice"],
        "/instruments": ["instrument-alice"],
        "/projects": ["alice-project"],
    }
    for path, identifiers in expected.items():
        response = client.get(path, params={"affiliation": "owner"})
        assert response.status_code == 200, response.text
        field = "project_id" if path == "/projects" else "unique_id"
        assert [item[field] for item in response.json()["items"]] == identifiers


def test_unknown_collection_and_search_parameters_are_rejected(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for path in ("/datasets", "/samples", "/instruments", "/projects"):
        response = client.get(path, params={"affilition": "owner"})
        assert response.status_code == 422, (path, response.text)
    for path in ("/datasets/search", "/samples/search", "/instruments/search", "/projects/search"):
        response = client.get(path, params={"q": "search", "affilition": "owner"})
        assert response.status_code == 422, (path, response.text)

    for path in (
        "/datasets/dataset-alice",
        "/samples/sample-alice",
        "/instruments/instrument-alice",
        "/projects/alice-project",
        "/resources/dataset-alice",
    ):
        response = client.get(path, params={"include_metdata": "true"})
        assert response.status_code == 422, (path, response.text)


def test_affiliation_owner_filters_search_endpoints(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    expected = {
        "/datasets/search": ("search", ["dataset-alice"]),
        "/samples/search": ("search", ["sample-alice"]),
        "/instruments/search": ("search", ["instrument-alice"]),
        "/projects/search": ("project", ["alice-project"]),
    }
    for path, (term, identifiers) in expected.items():
        response = client.get(path, params={"q": term, "affiliation": "owner"})
        assert response.status_code == 200, (path, response.text)
        field = "project_id" if path == "/projects/search" else "unique_id"
        assert [item[field] for item in response.json()["items"]] == identifiers

    for path, term, identifier in (
        ("/datasets/search", "search", "dataset-bob"),
        ("/samples/search", "search", "sample-bob"),
        ("/instruments/search", "search", "instrument-bob"),
    ):
        response = client.get(path, params={"q": term, "owner_id": BOB})
        assert response.status_code == 200, (path, response.text)
        assert _ids(response) == [identifier]


def test_dataset_sorts_are_deterministic_and_nulls_last(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    _seed_sortable_datasets(db_engine, group_id)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    expected = {
        ("created", "asc"): ["dataset-alice", "dataset-bob", "sort-b", "sort-c", "sort-d", "sort-a"],
        ("created", "desc"): ["sort-a", "sort-d", "sort-c", "sort-b", "dataset-bob", "dataset-alice"],
        ("updated", "asc"): ["dataset-alice", "dataset-bob", "sort-d", "sort-b", "sort-c", "sort-a"],
        ("updated", "desc"): ["sort-a", "sort-c", "sort-b", "sort-d", "dataset-bob", "dataset-alice"],
        ("name", "asc"): ["sort-b", "sort-c", "sort-d", "dataset-alice", "dataset-bob", "sort-a"],
        ("name", "desc"): ["dataset-bob", "dataset-alice", "sort-d", "sort-c", "sort-b", "sort-a"],
    }
    for (sort, direction), identifiers in expected.items():
        response = client.get("/datasets", params={"sort": sort, "direction": direction})
        assert response.status_code == 200, response.text
        assert _ids(response) == identifiers

    offset = client.get("/datasets", params={"sort": "name", "direction": "asc", "offset": 2, "limit": 2})
    assert offset.status_code == 200, offset.text
    assert _ids(offset) == expected[("name", "asc")][2:4]


def test_sample_sorts_support_both_directions(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for sort in ("created", "updated", "name"):
        ascending = client.get("/samples", params={"sort": sort, "direction": "asc"})
        descending = client.get("/samples", params={"sort": sort, "direction": "desc"})
        assert ascending.status_code == 200, ascending.text
        assert descending.status_code == 200, descending.text
        assert _ids(ascending) == ["sample-alice", "sample-bob"]
        assert _ids(descending) == ["sample-bob", "sample-alice"]


def test_sorted_cursor_is_opaque_bound_and_complete(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    _seed_sortable_datasets(db_engine, group_id)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])
    params = {"sort": "created", "direction": "asc", "limit": 2}

    first = client.get("/datasets", params=params)
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["total"] == 6
    assert first_body["next_cursor"].startswith("c1.")

    second = client.get("/datasets", params={**params, "cursor": first_body["next_cursor"]})
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["total"] is None

    third = client.get("/datasets", params={**params, "cursor": second_body["next_cursor"]})
    assert third.status_code == 200, third.text
    assert third.json()["next_cursor"] is None
    assert _ids(first) + _ids(second) + _ids(third) == [
        "dataset-alice", "dataset-bob", "sort-b", "sort-c", "sort-d", "sort-a",
    ]

    changed = client.get("/datasets", params={**params, "visibility": "public", "cursor": first_body["next_cursor"]})
    assert changed.status_code == 422
    tampered_cursor = first_body["next_cursor"][:-8] + ("A" if first_body["next_cursor"][-8] != "A" else "B") + first_body["next_cursor"][-7:]
    tampered = client.get("/datasets", params={**params, "cursor": tampered_cursor})
    assert tampered.status_code == 422

    auth_as(BOB, groups=[])
    other_user = client.get("/datasets", params={**params, "cursor": first_body["next_cursor"]})
    assert other_user.status_code == 422


def test_keyset_pagination_matches_every_explicit_order(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    _seed_sortable_datasets(db_engine, group_id)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for sort in [sort.value for sort in DatasetSort]:
        for direction in ("asc", "desc"):
            params = {"sort": sort, "direction": direction}
            expected = _ids(client.get("/datasets", params=params))
            actual = []
            cursor = None
            while True:
                page_params = {**params, "limit": 1}
                if cursor is not None:
                    page_params["cursor"] = cursor
                response = client.get("/datasets", params=page_params)
                assert response.status_code == 200, response.text
                actual.extend(_ids(response))
                cursor = response.json()["next_cursor"]
                if cursor is None:
                    break
            assert actual == expected


def test_dataset_anchor_is_inclusive_and_uses_deterministic_sorting(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    _seed_sortable_datasets(db_engine, group_id)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    ascending = client.get("/datasets", params={
        "anchor_mfid": "sort-c",
        "sort": "name",
        "direction": "asc",
        "limit": 2,
    })
    assert ascending.status_code == 200, ascending.text
    assert _ids(ascending) == ["sort-c", "sort-d"]
    assert ascending.json()["total"] == 6

    continuation = client.get("/datasets", params={
        "sort": "name",
        "direction": "asc",
        "limit": 2,
        "cursor": ascending.json()["next_cursor"],
    })
    assert continuation.status_code == 200, continuation.text
    assert _ids(continuation) == ["dataset-alice", "dataset-bob"]

    descending = client.get("/datasets", params={
        "anchor_mfid": "sort-c",
        "sort": "name",
        "direction": "desc",
        "limit": 2,
    })
    assert descending.status_code == 200, descending.text
    assert _ids(descending) == ["sort-c", "sort-b"]

    null_anchor = client.get("/datasets", params={
        "anchor_mfid": "sort-a",
        "sort": "name",
        "direction": "asc",
    })
    assert null_anchor.status_code == 200, null_anchor.text
    assert _ids(null_anchor) == ["sort-a"]


def test_sample_anchor_supports_both_directions(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    ascending = client.get("/samples", params={
        "anchor_mfid": "sample-alice",
        "sort": "created",
        "direction": "asc",
    })
    descending = client.get("/samples", params={
        "anchor_mfid": "sample-bob",
        "sort": "created",
        "direction": "desc",
    })
    assert ascending.status_code == 200, ascending.text
    assert descending.status_code == 200, descending.text
    assert _ids(ascending) == ["sample-alice", "sample-bob"]
    assert _ids(descending) == ["sample-bob", "sample-alice"]


def test_anchor_rejects_other_page_positions_and_hides_excluded_resources(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for path, anchor, wrong_type in (
        ("/datasets", "dataset-bob", "sample-alice"),
        ("/samples", "sample-bob", "dataset-alice"),
    ):
        for params in (
            {"anchor_mfid": anchor, "cursor": anchor},
            {"anchor_mfid": anchor, "offset": 0},
            {"anchor_mfid": anchor, "offset": 1},
        ):
            response = client.get(path, params=params)
            assert response.status_code == 422, (path, params, response.text)

        for params in (
            {"anchor_mfid": "missing"},
            {"anchor_mfid": anchor, "affiliation": "owner"},
            {"anchor_mfid": wrong_type},
        ):
            response = client.get(path, params=params)
            assert response.status_code == 404, (path, params, response.text)

    auth_as(BOB, groups=[])
    for path, anchor in (("/datasets", "dataset-alice"), ("/samples", "sample-alice")):
        inaccessible = client.get(path, params={"anchor_mfid": anchor})
        assert inaccessible.status_code == 404, (path, inaccessible.text)


def test_anchor_mfid_is_documented_only_for_dataset_and_sample_collections(client):
    paths = client.get("/openapi.json").json()["paths"]
    for path in ("/datasets", "/samples"):
        parameters = {
            parameter["name"]: parameter
            for parameter in paths[path]["get"]["parameters"]
        }
        anchor = parameters["anchor_mfid"]
        assert anchor["required"] is False
        assert "inclusive" in anchor["description"]

    for path in ("/projects", "/instruments"):
        names = {
            parameter["name"]
            for parameter in paths[path]["get"]["parameters"]
        }
        assert "anchor_mfid" not in names


def test_cursor_normalizes_equivalent_time_filters(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    first = client.get("/datasets", params={
        "sort": "created",
        "limit": 1,
        "creation_time_gte": "2025-12-31T16:00:00-08:00",
    })
    assert first.status_code == 200, first.text
    continuation = client.get("/datasets", params={
        "sort": "created",
        "limit": 1,
        "creation_time_gte": "2026-01-01T00:00:00+00:00",
        "cursor": first.json()["next_cursor"],
    })
    assert continuation.status_code == 200, continuation.text


def test_query_parameter_conflicts_and_time_validation_return_422(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    cases = [
        {"direction": "asc"},
        {"sort": "name", "cursor": "dataset-alice"},
        {"owner_id": ALICE, "owner_orcid": BOB},
        {"owner_id": ""},
        {"creation_time_gte": "2026-02-01T00:00:00+00:00", "creation_time_lte": "2026-01-01T00:00:00+00:00"},
        [("accessible_to_user", "")],
        [("affiliation", "maintainer")],
    ]
    for params in cases:
        response = client.get("/datasets", params=params)
        assert response.status_code == 422, (params, response.text)


def test_times_without_an_offset_are_utc(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    def ids(value):
        response = client.get("/datasets", params={"creation_time_gte": value})
        assert response.status_code == 200, response.text
        return [item["unique_id"] for item in response.json()["items"]]

    assert ids("2026-01-01T00:00:00") == ids("2026-01-01T00:00:00Z") == ids("2026-01-01T02:00:00+02:00")


def test_cursor_takes_precedence_over_offset(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for path, expected in (
        ("/datasets", ["dataset-alice"]),
        ("/samples", ["sample-alice"]),
    ):
        first = client.get(path, params={"limit": 1})
        assert first.status_code == 200, first.text
        continuation = client.get(path, params={
            "limit": 1,
            "cursor": first.json()["next_cursor"],
            "offset": 1000,
        })
        assert continuation.status_code == 200, continuation.text
        assert _ids(continuation) == expected
        assert continuation.json()["offset"] is None


def test_include_total_controls_count_without_changing_cursor(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for path in ("/datasets", "/samples"):
        default_page = client.get(path, params={"limit": 1})
        assert default_page.status_code == 200, default_page.text
        assert default_page.json()["total"] == 2

        suppressed = client.get(path, params={"limit": 1, "include_total": False})
        assert suppressed.status_code == 200, suppressed.text
        assert suppressed.json()["total"] is None

        deep_offset = client.get(path, params={"limit": 1, "offset": 1})
        assert deep_offset.status_code == 200, deep_offset.text
        assert deep_offset.json()["total"] is None

        requested = client.get(path, params={
            "limit": 1,
            "cursor": default_page.json()["next_cursor"],
            "include_total": True,
        })
        assert requested.status_code == 200, requested.text
        assert requested.json()["total"] == 2


def test_include_total_can_suppress_project_and_instrument_counts(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    for path in ("/projects", "/instruments"):
        response = client.get(path, params={"include_total": False})
        assert response.status_code == 200, response.text
        assert response.json()["total"] is None


def test_project_and_instrument_collections_support_compatible_cursors(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    with Session(db_engine) as session:
        session.add(Instrument(
            unique_id="instrument-null",
            instrument_id="null-created",
            instrument_name="Null created instrument",
            owner=ALICE,
            location="C",
        ))
        session.add(Resource(mfid="instrument-null", resource_type="instrument"))
        session.commit()
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    cases = (
        ("/projects", {"affiliation": "owner"}),
        ("/instruments", {"status": "maintenance"}),
    )
    for path, changed_filter in cases:
        expected = _ids(client.get(path))
        actual = []
        cursor = None
        first_cursor = None
        for page_number in range(len(expected)):
            params = {"limit": 1, "include_total": page_number == 0}
            if cursor is not None:
                params.update({"cursor": cursor, "offset": 999999})
            response = client.get(path, params=params)
            assert response.status_code == 200, (path, response.text)
            body = response.json()
            actual.extend(item["unique_id"] for item in body["items"])
            assert body["offset"] == (0 if page_number == 0 else None)
            assert body["total"] == (len(expected) if page_number == 0 else None)
            cursor = body["next_cursor"]
            if page_number == 0:
                first_cursor = cursor
                assert first_cursor.startswith("c1.")
                assert len(first_cursor) < 160

        assert actual == expected
        assert cursor is None
        changed = client.get(path, params={"cursor": first_cursor, **changed_filter})
        assert changed.status_code == 422, (path, changed.text)
        legacy = client.get(path, params={"cursor": expected[0]})
        assert legacy.status_code == 422, (path, legacy.text)


def test_default_cursor_accepts_legacy_values_and_emits_signed_values(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    legacy = client.get("/datasets", params={"cursor": "dataset-bob", "limit": 1})
    assert legacy.status_code == 200, legacy.text
    assert _ids(legacy) == ["dataset-alice"]

    first = client.get("/datasets", params={"limit": 1})
    assert first.status_code == 200, first.text
    assert first.json()["next_cursor"].startswith("c1.")
    continuation = client.get("/datasets", params={
        "limit": 2,
        "include_owner": True,
        "cursor": first.json()["next_cursor"],
    })
    assert continuation.status_code == 200, continuation.text
    assert continuation.json()["next_cursor"] is None

    repeated = client.get("/datasets", params=[("affiliation", "owner"), ("affiliation", "owner")])
    assert repeated.status_code == 200, repeated.text
    assert _ids(repeated) == ["dataset-alice"]


def test_legacy_exact_filters_remain_available(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    dataset = client.get("/datasets", params={"dataset_name": "Owned search dataset"})
    sample = client.get("/samples", params={"sample_name": "Owned search sample"})
    owner = client.get("/datasets", params={"owner_orcid": BOB})

    assert _ids(dataset) == ["dataset-alice"]
    assert _ids(sample) == ["sample-alice"]
    assert _ids(owner) == ["dataset-bob"]


def test_owner_id_filters_collections_and_matching_legacy_aliases(client, db_engine, auth_as):
    group_id = _seed_owned_resources(db_engine)
    auth_as(ALICE, groups=[(ALICE, group_id, Role.OWNER)])

    cases = (
        ("/datasets", "owner_orcid", "dataset-bob"),
        ("/samples", "owner_orcid", "sample-bob"),
        ("/instruments", "owner", "instrument-bob"),
    )
    for path, alias, expected in cases:
        neutral = client.get(path, params={"owner_id": BOB})
        matching_alias = client.get(path, params={"owner_id": BOB, alias: BOB})
        legacy = client.get(path, params={alias: BOB})
        assert neutral.status_code == 200, (path, neutral.text)
        assert matching_alias.status_code == 200, (path, matching_alias.text)
        assert legacy.status_code == 200, (path, legacy.text)
        assert _ids(neutral) == [expected]
        assert _ids(matching_alias) == [expected]
        assert _ids(legacy) == [expected]


def test_dataset_and_sample_column_sorts_order_by_label_with_nulls_last(client, make, act_as):
    ada = make.person("ada", last_name="Zed")
    bea = make.person("bea", last_name="Abe")
    beta = make.project("p-one", owner=ada, title="beta")
    alpha = make.project("p-two", owner=ada, members=[(bea, Role.EDITOR)], title="Alpha")
    xrd = make.instrument("xrd", owner=ada)
    afm = make.instrument("afm", owner=ada)
    d1 = make.dataset("d1", owner=ada, project=beta, instrument=xrd, measurement="XRD", session_name="s2", data_format="tif")
    d2 = make.dataset("d2", owner=bea, project=alpha, instrument=afm, measurement="afm", session_name="S1", data_format="CSV")
    d3 = make.dataset("d3", owner=ada)
    s1 = make.sample("s1", owner=bea, project=alpha, sample_type="Powder")
    s2 = make.sample("s2", owner=ada, project=beta, sample_type="film")
    s3 = make.sample("s3", owner=ada)
    act_as(ada)

    def order(path, sort, direction="asc"):
        response = client.get(path, params={"sort": sort, "direction": direction})
        assert response.status_code == 200, response.text
        return _ids(response)

    ada_datasets = sorted([d1.unique_id, d3.unique_id])
    for sort in ("measurement", "session", "data_format", "project", "instrument"):
        assert order("/datasets", sort) == [d2.unique_id, d1.unique_id, d3.unique_id], sort
        assert order("/datasets", sort, "desc") == [d1.unique_id, d2.unique_id, d3.unique_id], sort
    assert order("/datasets", "owner") == [d2.unique_id, *ada_datasets]
    assert order("/datasets", "unique_id") == sorted([d1.unique_id, d2.unique_id, d3.unique_id])

    assert order("/samples", "sample_type") == [s2.unique_id, s1.unique_id, s3.unique_id]
    assert order("/samples", "project") == [s1.unique_id, s2.unique_id, s3.unique_id]
    assert order("/samples", "owner") == [s1.unique_id, *sorted([s2.unique_id, s3.unique_id])]
    assert client.get("/samples", params={"sort": "measurement"}).status_code == 422

def test_a_name_at_the_length_cap_still_pages_and_a_longer_one_is_refused(client, make, act_as):
    act_as(make.person("ada"))
    names = ["a" + "\U0001F600" * 299, "b" + "\U0001F600" * 299]
    created = [client.post("/datasets", json={"dataset_name": name}).json()["unique_id"] for name in names]
    first = client.get("/datasets", params={"sort": "name", "limit": 1})
    second = client.get("/datasets", params={"sort": "name", "limit": 1, "cursor": first.json()["next_cursor"]})
    assert second.status_code == 200, second.text
    assert sorted(_ids(first) + _ids(second)) == sorted(created)
    assert client.post("/datasets", json={"dataset_name": "c" * 301}).status_code == 422


def _file(dataset, name, size):
    return AssociatedFile(store_id="mf-storage-prod", dataset_id=dataset.id, filename=name, size=size, sha256_hash="a" * 64,
                          storage_path=f"mf-storage-prod/{dataset.unique_id}/{name}")


def test_dataset_size_follows_its_files_as_they_are_added_changed_moved_and_deleted(make, db_engine):
    ada = make.person("ada")
    first = make.dataset("first", owner=ada)
    second = make.dataset("second", owner=ada)

    def sizes():
        with Session(db_engine) as session:
            return [session.get(Dataset, first.id).size, session.get(Dataset, second.id).size]

    with Session(db_engine) as session:
        a, b = _file(first, "a.txt", 10), _file(first, "b.txt", 5_000_000_000)
        session.add_all([a, b])
        session.commit()
        assert sizes() == [5_000_000_010, None]

        b.size = 20
        session.commit()
        assert sizes() == [30, None]

        b.dataset_id = second.id
        session.commit()
        assert sizes() == [10, 20]

        session.delete(a)
        session.commit()
        assert sizes() == [None, 20]


def test_concurrent_file_additions_to_one_dataset_both_count(make, db_engine):
    import threading
    import time
    from sqlalchemy import text

    ada = make.person("ada")
    dataset = make.dataset("busy", owner=ada)
    first = Session(db_engine)
    first.add(_file(dataset, "a.txt", 10))
    first.flush()

    def add_second_file():
        with Session(db_engine) as session:
            session.add(_file(dataset, "b.txt", 5))
            session.commit()

    worker = threading.Thread(target=add_second_file)
    worker.start()
    with db_engine.connect() as watcher:
        deadline = time.monotonic() + 10
        waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
        while not watcher.execute(text(waiting)).scalar():
            watcher.commit()
            assert time.monotonic() < deadline, "the second insert never waited for the first"
            time.sleep(0.05)
    first.commit()
    first.close()
    worker.join(10)
    with Session(db_engine) as session:
        assert session.get(Dataset, dataset.id).size == 15


def test_adding_a_file_does_not_wait_for_another_transactions_foreign_key_check(make, db_engine):
    from sqlalchemy import text

    ada = make.person("ada")
    dataset = make.dataset("checked", owner=ada)
    with db_engine.connect() as checking:
        checking.execute(text("SELECT 1 FROM dataset WHERE id = :id FOR KEY SHARE"), {"id": dataset.id})
        with Session(db_engine) as session:
            session.exec(text("SET LOCAL lock_timeout = '2s'"))
            session.add(_file(dataset, "a.txt", 10))
            session.commit()
        checking.rollback()
    with Session(db_engine) as session:
        assert session.get(Dataset, dataset.id).size == 10


def test_datasets_filter_and_sort_by_size(client, make, act_as, db_engine):
    ada = make.person("ada")
    small = make.dataset("small", owner=ada)
    large = make.dataset("large", owner=ada)
    empty = make.dataset("empty", owner=ada)
    with Session(db_engine) as session:
        session.add_all([_file(small, "a.txt", 10), _file(large, "b.txt", 1000)])
        session.commit()
    act_as(ada)

    assert {item["unique_id"]: item["size"] for item in client.get("/datasets").json()["items"]} == {
        small.unique_id: 10, large.unique_id: 1000, empty.unique_id: None,
    }
    assert _ids(client.get("/datasets", params={"sort": "size"})) == [large.unique_id, small.unique_id, empty.unique_id]
    assert _ids(client.get("/datasets", params={"sort": "size", "direction": "asc"})) == [small.unique_id, large.unique_id, empty.unique_id]
    assert _ids(client.get("/datasets", params={"size_gte": 11})) == [large.unique_id]
    assert _ids(client.get("/datasets", params={"size_lte": 999})) == [small.unique_id]
    facet = client.get("/datasets/facets", params={"field": "owner", "size_gte": 1}).json()
    assert [bucket["count"] for bucket in facet["items"]] == [2]
    assert client.get("/datasets", params={"size_gte": 5, "size_lte": 4}).status_code == 422
    assert client.get("/datasets", params={"size": 10}).status_code == 422


def test_sizes_command_corrects_stored_sizes_only_with_commit(make, db_engine, capsys):
    from app.cli.__main__ import main

    ada = make.person("ada")
    with_files = make.dataset("with-files", owner=ada)
    without_files = make.dataset("without-files", owner=ada)
    with Session(db_engine) as session:
        session.add(_file(with_files, "a.txt", 10))
        session.commit()
        session.exec(update(Dataset).where(Dataset.id == with_files.id).values(size=7))
        session.exec(update(Dataset).where(Dataset.id == without_files.id).values(size=99))
        session.commit()

    def sizes():
        with Session(db_engine) as session:
            return [session.get(Dataset, with_files.id).size, session.get(Dataset, without_files.id).size]

    assert main(["datasets", "sizes"]) == 0
    assert sizes() == [7, 99]
    assert "2 datasets" in capsys.readouterr().err
    assert main(["datasets", "sizes", "--commit"]) == 0
    assert sizes() == [10, None]
    assert main(["datasets", "sizes"]) == 0
    assert "0 datasets" in capsys.readouterr().err


def test_sizes_command_needs_the_production_confirmation_to_commit(db_engine, monkeypatch):
    from types import SimpleNamespace

    import pytest
    from sqlalchemy import text

    from app.cli import datasets as datasets_cli

    with db_engine.connect() as connection:
        monkeypatch.setenv("ALEMBIC_PRODUCTION_DATABASE", connection.execute(text("SELECT current_database()")).scalar())
    assert datasets_cli._run_sizes(SimpleNamespace(commit=False, yes_this_is_production=False)) == 0
    with pytest.raises(RuntimeError, match="production"):
        datasets_cli._run_sizes(SimpleNamespace(commit=True, yes_this_is_production=False))
    assert datasets_cli._run_sizes(SimpleNamespace(commit=True, yes_this_is_production=True)) == 0
