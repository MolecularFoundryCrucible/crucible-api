import pytest
from sqlmodel import Session, select

from app.tables import Dataset, DatasetLink, DatasetSampleLink, Sample, SampleLink


@pytest.fixture
def project_mfid(make, db_engine, act_as):
    """Signs in a reader of the project and its accessible sample and dataset, but not the private ones."""
    owner = make.person("owner")
    reader = make.person("reader")
    project = make.project("relationship-project", owner=owner)
    make.grant(project.unique_id, to=reader)
    ids = {}
    for mfid in ("sample_accessible", "sample_private", "dataset_accessible", "dataset_private"):
        build = make.sample if mfid.startswith("sample") else make.dataset
        ids[mfid] = build(mfid, owner=owner, project=project, unique_id=mfid).id
        if mfid.endswith("_accessible"):
            make.grant(mfid, to=reader)
    with Session(db_engine) as session:
        session.add_all([
            SampleLink(parent_sample_id=ids["sample_private"], sample_id=ids["sample_accessible"]),
            DatasetLink(parent_dataset_id=ids["dataset_private"], child_dataset_id=ids["dataset_accessible"]),
            DatasetSampleLink(dataset_id=ids["dataset_accessible"], sample_id=ids["sample_private"]),
            DatasetSampleLink(dataset_id=ids["dataset_private"], sample_id=ids["sample_accessible"]),
        ])
        session.commit()
    act_as(reader)
    return project.unique_id


def test_sample_lineage_requires_access_to_starting_sample(client, project_mfid):

    response = client.get("/samples/sample_private/children")

    assert response.status_code == 403, response.text


def test_sample_lineage_omits_inaccessible_relatives(client, project_mfid):

    response = client.get("/samples/sample_accessible/parents")

    assert response.status_code == 200, response.text
    assert response.json()["items"] == []


def test_sample_dataset_relationships_filter_both_directions(client, project_mfid):

    samples = client.get("/samples", params={"dataset_mfid": "dataset_accessible"})
    datasets = client.get("/datasets", params={"sample_mfid": "sample_accessible"})

    assert samples.status_code == 200, samples.text
    assert samples.json()["items"] == []
    assert datasets.status_code == 200, datasets.text
    assert datasets.json()["items"] == []


def test_collection_relationship_filters_are_symmetric(client, db_engine, project_mfid):
    with Session(db_engine) as session:
        sample = session.exec(select(Sample).where(Sample.unique_id == "sample_accessible")).one()
        dataset = session.exec(select(Dataset).where(Dataset.unique_id == "dataset_accessible")).one()
        session.add(DatasetSampleLink(sample_id=sample.id, dataset_id=dataset.id))
        session.commit()

    datasets = client.get("/datasets", params={"sample_mfid": "sample_accessible"})
    samples = client.get("/samples", params={"dataset_mfid": "dataset_accessible"})

    assert datasets.status_code == 200, datasets.text
    assert [item["unique_id"] for item in datasets.json()["items"]] == ["dataset_accessible"]
    assert samples.status_code == 200, samples.text
    assert [item["unique_id"] for item in samples.json()["items"]] == ["sample_accessible"]


def test_collection_relationship_filters_require_readable_start(client, project_mfid):

    datasets = client.get("/datasets", params={"sample_mfid": "sample_private"})
    samples = client.get("/samples", params={"dataset_mfid": "dataset_private"})

    assert datasets.status_code == 404, datasets.text
    assert samples.status_code == 404, samples.text


def test_sample_graphs_omit_inaccessible_nodes(client, project_mfid):

    entity_graph = client.get("/entity_graph_cte/sample_accessible")
    project_graph = client.get(f"/project_graph/{project_mfid}")

    assert entity_graph.status_code == 200, entity_graph.text
    assert project_graph.status_code == 200, project_graph.text
    assert "sample_private" not in {node["id"] for node in entity_graph.json()["nodes"]}
    assert "sample_private" not in {node["id"] for node in project_graph.json()["nodes"]}


def test_dataset_graphs_do_not_leak_inaccessible_parent_ids(client, project_mfid):

    entity_graph = client.get("/entity_graph_cte/dataset_accessible")
    project_graph = client.get(f"/project_graph/{project_mfid}")

    assert entity_graph.status_code == 200, entity_graph.text
    assert project_graph.status_code == 200, project_graph.text
    assert "dataset_private" not in {node["id"] for node in entity_graph.json()["nodes"]}
    assert "dataset_private" not in {node["id"] for node in project_graph.json()["nodes"]}
