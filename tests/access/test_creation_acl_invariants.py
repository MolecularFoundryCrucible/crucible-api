from sqlmodel import Session, delete, select, update

from app.tables import AccessGroup, Dataset, Project, Resource, ResourceACL, Sample, User
from app.auth.permissions import PUBLIC_GROUP_NAME, PlatformRole
from app.services.resources.access import set_public


def test_dataset_creation_rolls_back_when_owner_group_is_missing(
    client,
    db_engine,
    auth_as,
):
    with Session(db_engine) as session:
        session.add(User(
            first_name="Missing",
            last_name="Group",
            email="dataset-owner@example.org",
            unique_id="0000-0001-2345-6789",
        ))
        session.commit()
    auth_as("0000-0001-2345-6789", groups=[])
    response = client.post("/datasets", json={"dataset_name": "missing-owner-group"})
    assert response.status_code == 409

    with Session(db_engine) as session:
        assert session.exec(
            select(Dataset).where(Dataset.dataset_name == "missing-owner-group")
        ).one_or_none() is None
        assert session.exec(select(Resource)).all() == []
        assert session.exec(select(ResourceACL)).all() == []


def test_sample_creation_rolls_back_when_owner_group_is_missing(
    client,
    db_engine,
    auth_as,
):
    with Session(db_engine) as session:
        session.add(User(
            first_name="Missing",
            last_name="Group",
            email="sample-owner@example.org",
            unique_id="0000-0002-3456-7890",
        ))
        session.commit()
    auth_as("0000-0002-3456-7890", groups=[])
    response = client.post("/samples", json={"sample_name": "missing-owner-group"})
    assert response.status_code == 409

    with Session(db_engine) as session:
        assert session.exec(
            select(Sample).where(Sample.sample_name == "missing-owner-group")
        ).one_or_none() is None
        assert session.exec(select(Resource)).all() == []
        assert session.exec(select(ResourceACL)).all() == []


def test_dataset_creation_rolls_back_when_project_group_is_missing(
    client,
    db_engine,
    make,
    auth_as,
):
    owner = make.person("owner")
    with Session(db_engine) as session:
        project = Project(project_id="missing-project-group", organization="LBNL")
        session.add(project)
        session.commit()
        project_mfid = project.unique_id

    auth_as("platform-admin", groups=[], platform_role=PlatformRole.ADMIN)
    response = client.post("/datasets", json={
        "dataset_name": "project-group-rollback",
        "owner": owner.unique_id,
        "project_id": "missing-project-group",
    })
    assert response.status_code == 409
    assert response.json()["detail"] == f"Project '{project_mfid}' has no access group"

    with Session(db_engine) as session:
        assert session.exec(
            select(Dataset).where(Dataset.dataset_name == "project-group-rollback")
        ).one_or_none() is None
        assert session.exec(select(Resource)).all() == []
        assert session.exec(select(ResourceACL)).all() == []


def test_publishing_rolls_back_when_public_group_is_missing(
    client,
    db_engine,
    make,
    act_as,
):
    service_account = make.service_account()
    with Session(db_engine) as session:
        session.exec(delete(AccessGroup).where(AccessGroup.group_name == PUBLIC_GROUP_NAME))
        session.commit()
    act_as(service_account)
    response = client.post("/samples", json={
        "sample_name": "missing-public-group",
        "public": True,
    })
    assert response.status_code == 409
    assert response.json()["detail"] == "Public access group is not provisioned"

    with Session(db_engine) as session:
        assert session.exec(
            select(Sample).where(Sample.sample_name == "missing-public-group")
        ).one_or_none() is None
        assert session.exec(select(Resource)).all() == []
        assert session.exec(select(ResourceACL)).all() == []


def test_unpublishing_without_public_group_marks_the_record_private(db_engine, make):
    dataset = make.dataset("was-public", owner=make.person())
    with Session(db_engine) as session:
        session.exec(update(Dataset).where(Dataset.unique_id == dataset.unique_id).values(public=True))
        session.exec(update(Resource).where(Resource.mfid == dataset.unique_id).values(public=True))
        session.exec(delete(AccessGroup).where(AccessGroup.group_name == PUBLIC_GROUP_NAME))
        set_public(session, dataset.unique_id, False)
        session.commit()
        assert session.exec(select(Dataset.public).where(Dataset.unique_id == dataset.unique_id)).one() is False
        assert session.exec(select(Resource.public).where(Resource.mfid == dataset.unique_id)).one() is False
