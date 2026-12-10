from sqlalchemy import update
from sqlmodel import Session, select

from app.tables import AssociatedFile, Dataset, DatasetSampleLink, Project, Resource, Sample, User
from app.auth.permissions import PlatformRole


def _project(session, mfid):
    lead = session.exec(select(User).where(User.unique_id == "project-lead")).first()
    if lead is None:
        lead = User(first_name="Project", last_name="Lead", unique_id="project-lead")
        session.add(lead)
        session.flush()
    session.add(Project(unique_id=mfid, project_id=mfid, organization="MF", project_lead_orcid=lead.unique_id))
    session.flush()


def _resource_pair(db_engine, *, project_mfid="project-one", dataset_name="Dataset One"):
    with Session(db_engine) as session:
        _project(session, project_mfid)
        dataset = Dataset(
            unique_id="dataset-one",
            dataset_name=dataset_name,
            project_mfid=project_mfid,
        )
        sample = Sample(
            unique_id="sample-one",
            sample_name="Sample One",
            project_mfid=project_mfid,
        )
        session.add_all([
            dataset,
            sample,
            Resource(mfid=dataset.unique_id, resource_type="dataset"),
            Resource(mfid=sample.unique_id, resource_type="sample"),
        ])
        session.commit()
        if dataset_name is None:
            session.execute(update(Dataset).where(Dataset.unique_id == "dataset-one").values(dataset_name=None))
            session.commit()


def test_service_account_can_read_but_not_edit_private_resources(client, db_engine, auth_as):
    _resource_pair(db_engine)
    auth_as(
        "service-account",
        groups=[],
        platform_role=PlatformRole.CONTRIBUTOR,
        is_service_account=True,
    )

    listed = client.get("/datasets")
    updated = client.patch("/datasets/dataset-one", json={"dataset_name": "Changed"})

    assert listed.status_code == 200, listed.text
    assert [item["unique_id"] for item in listed.json()["items"]] == ["dataset-one"]
    assert updated.status_code == 403, updated.text


def test_service_account_can_add_a_file_without_updating_an_existing_one(client, db_engine, auth_as):
    _resource_pair(db_engine)
    auth_as(
        "service-account",
        groups=[],
        platform_role=PlatformRole.CONTRIBUTOR,
        is_service_account=True,
    )

    created = client.post(
        "/datasets/dataset-one/files",
        json={"filename": "first.dat", "size": 10, "sha256_hash": "same-hash", "storage_backend": "globus"},
    )
    repeated = client.post(
        "/datasets/dataset-one/files",
        json={"filename": "first.dat", "size": 99, "sha256_hash": "other-hash", "storage_backend": "globus"},
    )

    assert created.status_code == 200, created.text
    assert repeated.status_code == 409, repeated.text
    assert repeated.json()["detail"]["file_mfid"] == created.json()["mfid"]
    with Session(db_engine) as session:
        files = session.exec(select(AssociatedFile)).all()
        assert [(f.size, f.sha256_hash) for f in files] == [(10, "same-hash")]


def test_service_account_can_link_resources_in_the_same_project(client, db_engine, auth_as):
    _resource_pair(db_engine)
    auth_as(
        "service-account",
        groups=[],
        platform_role=PlatformRole.CONTRIBUTOR,
        is_service_account=True,
    )

    response = client.post("/datasets/dataset-one/samples/sample-one")

    assert response.status_code == 200, response.text
    with Session(db_engine) as session:
        assert session.exec(select(DatasetSampleLink)).one_or_none() is not None


def test_linking_a_sample_to_an_unnamed_dataset_returns_the_link(client, db_engine, auth_as):
    _resource_pair(db_engine, dataset_name=None)
    auth_as(
        "service-account",
        groups=[],
        platform_role=PlatformRole.CONTRIBUTOR,
        is_service_account=True,
    )

    response = client.post("/datasets/dataset-one/samples/sample-one")

    assert response.status_code == 200, response.text
    assert response.json()["dataset_name"] is None


def test_service_account_cannot_link_resources_across_projects(client, db_engine, auth_as):
    _resource_pair(db_engine)
    with Session(db_engine) as session:
        _project(session, "project-two")
        sample = session.exec(select(Sample).where(Sample.unique_id == "sample-one")).one()
        sample.project_mfid = "project-two"
        session.add(sample)
        session.commit()
    auth_as(
        "service-account",
        groups=[],
        platform_role=PlatformRole.CONTRIBUTOR,
        is_service_account=True,
    )

    response = client.post("/datasets/dataset-one/samples/sample-one")

    assert response.status_code == 403, response.text
    with Session(db_engine) as session:
        assert session.exec(select(DatasetSampleLink)).one_or_none() is None
