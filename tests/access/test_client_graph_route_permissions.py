from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlmodel import Session

import app.api.routes.entities as entities_routes
from app.auth.authentication import load_principal
from app.tables import DatasetLink, DatasetSampleLink, DeletionRequest, SampleLink
from app.auth.permissions import PlatformRole, Principal


def _records(make, world, mfids, **fields):
    """Samples (s...) and datasets (d...) owned by world.owner, which world.reader may read except
    sample-private and dataset-private. Returns their row ids by mfid."""
    ids = {}
    for mfid in mfids:
        build = make.sample if mfid.startswith("s") else make.dataset
        ids[mfid] = build(mfid, owner=world.owner, unique_id=mfid, **fields).id
        if mfid not in ("sample-private", "dataset-private"):
            make.grant(mfid, to=world.user)
    return ids


def _link(db_engine, *rows):
    with Session(db_engine) as session:
        session.add_all(rows)
        session.commit()


@pytest.fixture
def world(make, db_engine):
    world = SimpleNamespace(owner=make.person("owner"), user=make.person("reader"))
    world.project = make.project("project-graph-slug", owner=world.owner)
    ids = world.ids = _records(make, world, [
        "sample-visible-root", "sample-private", "sample-visible-beyond-private", "sample-deleted",
        "dataset-visible-root", "dataset-private", "dataset-visible-beyond-private",
    ], project=world.project)
    _link(
        db_engine,
        SampleLink(parent_sample_id=ids["sample-visible-root"], sample_id=ids["sample-private"]),
        SampleLink(parent_sample_id=ids["sample-private"], sample_id=ids["sample-visible-beyond-private"]),
        SampleLink(parent_sample_id=ids["sample-visible-root"], sample_id=ids["sample-deleted"]),
        DatasetLink(parent_dataset_id=ids["dataset-visible-root"], child_dataset_id=ids["dataset-private"]),
        DatasetLink(parent_dataset_id=ids["dataset-private"], child_dataset_id=ids["dataset-visible-beyond-private"]),
        DatasetSampleLink(sample_id=ids["sample-visible-root"], dataset_id=ids["dataset-private"]),
        DatasetSampleLink(sample_id=ids["sample-private"], dataset_id=ids["dataset-visible-root"]),
        DeletionRequest(resource_id="sample-deleted", requester_id=world.user.unique_id, status="pending"),
    )
    with Session(db_engine) as session:
        world.reader = load_principal(session, world.user.id)
    return world


def test_entity_graph_does_not_traverse_private_sample_bridge(world):
    graph = entities_routes.entity_graph_cte(
        "sample-visible-root",
        world.reader,
        recursive=True,
    )

    assert {node["id"] for node in graph["nodes"]} == {"sample-visible-root"}
    assert graph["edges"] == []


def test_entity_graph_does_not_traverse_private_dataset_bridge(world):
    graph = entities_routes.entity_graph_cte(
        "dataset-visible-root",
        world.reader,
        recursive=True,
    )

    assert {node["id"] for node in graph["nodes"]} == {"dataset-visible-root"}
    assert graph["edges"] == []


def test_project_graph_returns_only_visible_active_resources(world):
    graph = entities_routes.project_graph(
        "project-graph-slug",
        world.reader,
    )

    assert {node["id"] for node in graph["nodes"]} == {
        "sample-visible-root",
        "sample-visible-beyond-private",
        "dataset-visible-root",
        "dataset-visible-beyond-private",
    }
    assert graph["edges"] == []


def test_entity_graph_hides_inaccessible_root(world):
    with pytest.raises(HTTPException) as exc:
        entities_routes.entity_graph_cte(
            "sample-private",
            world.reader,
            recursive=True,
        )

    assert exc.value.status_code == 404


def test_recursive_entity_graph_handles_visible_lineage_cycle(db_engine, world):
    root, other = world.ids["sample-visible-root"], world.ids["sample-visible-beyond-private"]
    _link(
        db_engine,
        SampleLink(parent_sample_id=root, sample_id=other),
        SampleLink(parent_sample_id=other, sample_id=root),
    )

    graph = entities_routes.entity_graph_cte(
        "sample-visible-root",
        world.reader,
        recursive=True,
    )

    assert {node["id"] for node in graph["nodes"]} == {
        "sample-visible-root",
        "sample-visible-beyond-private",
    }
    assert len(graph["edges"]) == 2


def test_platform_admin_graph_still_excludes_pending_deletions(world):
    principal = Principal(
        user_id="platform-admin",
        platform_role=PlatformRole.ADMIN,
    )

    graph = entities_routes.project_graph(world.project.unique_id, principal)

    assert "sample-private" in {node["id"] for node in graph["nodes"]}
    assert "dataset-private" in {node["id"] for node in graph["nodes"]}
    assert "sample-deleted" not in {node["id"] for node in graph["nodes"]}


def _visible_chain(make, db_engine, world):
    ids = _records(make, world, ["s-a", "s-b", "d-a", "d-b", "d-c"])
    _link(
        db_engine,
        SampleLink(parent_sample_id=ids["s-a"], sample_id=ids["s-b"], relationship_type="is_part_of"),
        DatasetSampleLink(sample_id=ids["s-b"], dataset_id=ids["d-a"]),
        DatasetLink(parent_dataset_id=ids["d-a"], child_dataset_id=ids["d-b"], relationship_type="is_derived_from"),
        DatasetLink(parent_dataset_id=ids["d-b"], child_dataset_id=ids["d-c"]),
    )


@pytest.mark.parametrize("root", ["s-a", "d-c"])
def test_recursive_graph_spans_samples_and_datasets(make, db_engine, world, root):
    _visible_chain(make, db_engine, world)

    graph = entities_routes.entity_graph_cte(root, world.reader, recursive=True)

    assert {node["id"] for node in graph["nodes"]} == {"s-a", "s-b", "d-a", "d-b", "d-c"}
    assert {(edge["source"], edge["target"], edge["relationship_type"]) for edge in graph["edges"]} == {
        ("s-a", "s-b", "is_part_of"),
        ("s-b", "d-a", None),
        ("d-a", "d-b", "is_derived_from"),
        ("d-b", "d-c", None),
    }


def test_one_hop_graph_returns_direct_neighbours(make, db_engine, world):
    _visible_chain(make, db_engine, world)

    graph = entities_routes.entity_graph_cte("d-b", world.reader, recursive=False)

    assert {node["id"] for node in graph["nodes"]} == {"d-a", "d-b", "d-c", "s-b"}
    assert {(edge["source"], edge["target"]) for edge in graph["edges"]} == {("d-a", "d-b"), ("d-b", "d-c"), ("s-b", "d-a")}


@pytest.mark.parametrize("root", ["sample-visible-root", "dataset-visible-root"])
def test_one_hop_graph_hides_private_and_deleted_neighbours(world, root):
    graph = entities_routes.entity_graph_cte(root, world.reader, recursive=False)

    assert {node["id"] for node in graph["nodes"]} == {root}
    assert graph["edges"] == []
