from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.responses import Response
from sqlmodel import Session

import app.api.routes.datasets as datasets_routes
import app.api.routes.resources as resources_routes
import app.api.routes.samples as samples_routes
import app.services.resources.details as resource_details
from app.auth.authentication import load_principal
from app.tables import Dataset, DatasetLink, DatasetSampleLink, DeletionRequest, Sample, SampleLink
from app.models.query_params import (
    DatasetDetailQuery,
    DatasetListQuery,
    ResourceDetailQuery,
    SampleDetailQuery,
    SampleListQuery,
)
from app.services.resources.links import fetch_readable_links, fetch_readable_sample_datasets
from app.auth.permissions import PlatformRole, Principal


@pytest.fixture
def world(make, db_engine):
    """A reader of dataset-root and sample-root, their visible and deleted relatives, but not the
    private ones."""
    owner, reader = make.person("owner"), make.person("reader")
    ids = {}
    for kind, build in (("dataset", make.dataset), ("sample", make.sample)):
        for name in ("root", "visible-parent", "visible-child", "private", "deleted"):
            mfid = f"{kind}-{name}"
            ids[mfid] = build(mfid, owner=owner, unique_id=mfid).id
            if name != "private":
                make.grant(mfid, to=reader)
    with Session(db_engine) as session:
        session.add_all([
            DatasetLink(parent_dataset_id=ids["dataset-visible-parent"], child_dataset_id=ids["dataset-root"]),
            DatasetLink(parent_dataset_id=ids["dataset-private"], child_dataset_id=ids["dataset-root"]),
            DatasetLink(parent_dataset_id=ids["dataset-root"], child_dataset_id=ids["dataset-visible-child"]),
            DatasetLink(parent_dataset_id=ids["dataset-root"], child_dataset_id=ids["dataset-private"]),
            DatasetLink(parent_dataset_id=ids["dataset-root"], child_dataset_id=ids["dataset-deleted"]),
            SampleLink(parent_sample_id=ids["sample-visible-parent"], sample_id=ids["sample-root"]),
            SampleLink(parent_sample_id=ids["sample-private"], sample_id=ids["sample-root"]),
            SampleLink(parent_sample_id=ids["sample-root"], sample_id=ids["sample-visible-child"]),
            SampleLink(parent_sample_id=ids["sample-root"], sample_id=ids["sample-private"]),
            SampleLink(parent_sample_id=ids["sample-root"], sample_id=ids["sample-deleted"]),
            DatasetSampleLink(dataset_id=ids["dataset-root"], sample_id=ids["sample-root"]),
            DatasetSampleLink(dataset_id=ids["dataset-root"], sample_id=ids["sample-private"]),
            DatasetSampleLink(dataset_id=ids["dataset-root"], sample_id=ids["sample-deleted"]),
            DatasetSampleLink(dataset_id=ids["dataset-private"], sample_id=ids["sample-root"]),
            DatasetSampleLink(dataset_id=ids["dataset-deleted"], sample_id=ids["sample-root"]),
            DeletionRequest(resource_id="dataset-deleted", requester_id=reader.unique_id, status="pending"),
            DeletionRequest(resource_id="sample-deleted", requester_id=reader.unique_id, status="approved"),
        ])
        session.commit()
        return SimpleNamespace(reader=load_principal(session, reader.id), dataset_id=ids["dataset-root"], sample_id=ids["sample-root"])


def _link_ids(links):
    return {
        (link.unique_id, link.direction)
        for link in links
    }


def _request():
    return Request({"type": "http", "query_string": b"", "headers": []})


def test_singleton_link_helper_filters_each_target(db_engine, world):
    principal = world.reader
    with Session(db_engine) as session:
        dataset = session.get(Dataset, world.dataset_id)
        sample = session.get(Sample, world.sample_id)

        dataset_links = fetch_readable_links(
            session, principal, "dataset", dataset
        )
        sample_links = fetch_readable_links(
            session, principal, "sample", sample
        )
        sample_datasets = fetch_readable_sample_datasets(
            session, principal, sample.id
        )

    assert _link_ids(dataset_links) == {
        ("dataset-visible-parent", "source"),
        ("dataset-visible-child", "target"),
        ("sample-root", "undirected"),
    }
    assert _link_ids(sample_links) == {
        ("sample-visible-parent", "source"),
        ("sample-visible-child", "target"),
        ("dataset-root", "undirected"),
    }
    assert [dataset.unique_id for dataset in sample_datasets] == ["dataset-root"]


def test_singleton_and_generic_routes_filter_expanded_links(world):
    principal = world.reader

    dataset = datasets_routes.read_dataset(
        principal,
        "dataset-root",
        DatasetDetailQuery(include_links=True),
    )
    sample = samples_routes.read_sample(
        "sample-root",
        principal,
        SampleDetailQuery(include_links=True, include_datasets=True),
    )
    generic_sample = resources_routes.get_resource(
        principal,
        "sample-root",
        ResourceDetailQuery(include_links=True, include_datasets=True),
    )
    generic_links = resources_routes.get_resource_links(
        "dataset-root",
        principal,
    )

    assert _link_ids(dataset.links) == {
        ("dataset-visible-parent", "source"),
        ("dataset-visible-child", "target"),
        ("sample-root", "undirected"),
    }
    assert _link_ids(sample.links) == {
        ("sample-visible-parent", "source"),
        ("sample-visible-child", "target"),
        ("dataset-root", "undirected"),
    }
    assert [dataset["unique_id"] for dataset in sample.model_dump()["datasets"]] == ["dataset-root"]
    assert [dataset["unique_id"] for dataset in generic_sample.model_dump()["datasets"]] == ["dataset-root"]
    assert dataset.capabilities.model_dump() == {
        "can_edit": False,
        "can_manage_access": False,
        "can_view_access": True,
        "can_change_status": False,
        "can_transfer": False,
        "can_delete": False,
        "can_delete_files": False,
        "can_request_deletion": False,
        "max_grant_role": None,
    }
    assert sample.capabilities == dataset.capabilities
    assert generic_sample.capabilities == dataset.capabilities
    assert _link_ids(generic_links) == _link_ids(dataset.links)


def test_singleton_sample_can_omit_embedded_datasets_without_omitting_links(world):
    principal = world.reader

    sample = samples_routes.read_sample(
        "sample-root",
        principal,
        SampleDetailQuery(include_links=True, include_datasets=False),
    )
    generic_sample = resources_routes.get_resource(
        principal,
        "sample-root",
        ResourceDetailQuery(include_links=True, include_datasets=False),
    )

    assert sample.model_dump()["datasets"] is None
    assert generic_sample.model_dump()["datasets"] is None
    assert _link_ids(sample.links) == {
        ("sample-visible-parent", "source"),
        ("sample-visible-child", "target"),
        ("dataset-root", "undirected"),
    }
    assert _link_ids(generic_sample.links) == _link_ids(sample.links)


def test_singleton_sample_omits_dataset_query_when_expansions_are_disabled(
    world,
    monkeypatch,
):
    principal = world.reader

    def unexpected_dataset_query(*args, **kwargs):
        raise AssertionError("dataset relationship query should be skipped")

    monkeypatch.setattr(
        resource_details,
        "fetch_readable_sample_datasets",
        unexpected_dataset_query,
    )

    sample = samples_routes.read_sample(
        "sample-root",
        principal,
        SampleDetailQuery(include_links=False, include_datasets=False),
    )

    assert sample.model_dump()["datasets"] is None
    assert sample.links is None


def test_collection_link_expansion_stays_filtered_and_batched(world):
    principal = world.reader

    datasets = datasets_routes.list_datasets(
        principal,
        _request(),
        Response(),
        DatasetListQuery(include_links=True),
    )
    samples = samples_routes.list_samples(
        principal,
        _request(),
        Response(),
        SampleListQuery(include_links=True),
    )

    dataset_root = next(item for item in datasets.items if item.unique_id == "dataset-root")
    sample_root = next(item for item in samples.items if item.unique_id == "sample-root")
    assert dataset_root.capabilities is None
    assert sample_root.capabilities is None
    assert _link_ids(dataset_root.links) == {
        ("dataset-visible-parent", "source"),
        ("dataset-visible-child", "target"),
        ("sample-root", "undirected"),
    }
    assert _link_ids(sample_root.links) == {
        ("sample-visible-parent", "source"),
        ("sample-visible-child", "target"),
        ("dataset-root", "undirected"),
    }


def test_platform_admin_sees_private_but_not_deleted_links(db_engine, world):
    principal = Principal(
        user_id="platform-admin",
        platform_role=PlatformRole.ADMIN,
    )
    with Session(db_engine) as session:
        dataset = session.get(Dataset, world.dataset_id)
        links = fetch_readable_links(session, principal, "dataset", dataset)

    assert ("dataset-private", "source") in _link_ids(links)
    assert ("dataset-private", "target") in _link_ids(links)
    assert ("sample-private", "undirected") in _link_ids(links)
    assert not any("deleted" in unique_id for unique_id, _ in _link_ids(links))
