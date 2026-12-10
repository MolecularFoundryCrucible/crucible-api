import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlmodel import Session, select

from app.api.routes import resources as resources_routes
from app.services.resources import metadata
from app.tables import Resource, ScientificMetadataBinary
from app.auth.permissions import PlatformRole, Principal


@pytest.fixture(autouse=True)
def dataset_r1(db_engine):
    with Session(db_engine) as session:
        session.add(Resource(mfid="r1", resource_type="dataset"))
        session.commit()


@pytest.mark.parametrize("first_exists", [False, True])
def test_concurrent_metadata_patches_keep_both_updates(db_engine, monkeypatch, first_exists):
    if first_exists:
        with Session(db_engine) as session:
            session.add(ScientificMetadataBinary(unique_id="r1", scientific_metadata={"base": 1}))
            session.commit()
    original = metadata.stored_metadata

    def slow_stored_metadata(*args):
        time.sleep(0.3)
        return original(*args)
    monkeypatch.setattr(metadata, "stored_metadata", slow_stored_metadata)
    admin = Principal(user_id="admin", platform_role=PlatformRole.ADMIN)

    def patch(update):
        metadata.write_metadata_document(db_engine, admin, "r1", update, "merge", None)

    with ThreadPoolExecutor(2) as pool:
        for future in [pool.submit(patch, {"a": 1}), pool.submit(patch, {"b": 2})]:
            future.result()

    with Session(db_engine) as session:
        stored = session.exec(select(ScientificMetadataBinary).where(ScientificMetadataBinary.unique_id == "r1")).all()
    assert len(stored) == 1
    assert stored[0].scientific_metadata == ({"base": 1} if first_exists else {}) | {"a": 1, "b": 2}


def test_concurrent_patches_under_one_nested_block_keep_both_entries(db_engine, monkeypatch):
    with Session(db_engine) as session:
        session.add(ScientificMetadataBinary(unique_id="r1", scientific_metadata={"gc_chromatograms": {"run0.ASC": {"peaks": [0]}}}))
        session.commit()
    original = metadata.stored_metadata

    def slow_stored_metadata(*args):
        time.sleep(0.3)
        return original(*args)
    monkeypatch.setattr(metadata, "stored_metadata", slow_stored_metadata)
    admin = Principal(user_id="admin", platform_role=PlatformRole.ADMIN)

    def patch(update):
        metadata.write_metadata_document(db_engine, admin, "r1", update, "merge", None)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(patch, {"gc_chromatograms": {f"run{n}.ASC": {"peaks": [n]}}}) for n in (1, 2)]
        for future in futures:
            future.result()

    with Session(db_engine) as session:
        stored = session.exec(select(ScientificMetadataBinary).where(ScientificMetadataBinary.unique_id == "r1")).one()
    assert stored.scientific_metadata == {"gc_chromatograms": {f"run{n}.ASC": {"peaks": [n]} for n in (0, 1, 2)}}


def test_deletion_request_and_new_dataset_cannot_both_succeed(db_engine, monkeypatch, auth_as):
    from fastapi.testclient import TestClient
    from app.api.main import app
    from app.tables import AccessGroup, Dataset, Project, User
    from app.auth.permissions import AccessGroupType
    with Session(db_engine) as session:
        session.add_all([User(unique_id="lead", first_name="L", last_name="D", email=None), User(unique_id="admin", first_name="A", last_name="D", email=None)])
        session.flush()
        project = Project(project_id="racing", organization="MF", project_lead_orcid="lead")
        session.add(project)
        session.flush()
        session.add_all([Resource(mfid=project.unique_id, resource_type="project"),
                         AccessGroup(group_name=project.unique_id, group_type=AccessGroupType.PROJECT.value),
                         AccessGroup(group_name="admin", group_type=AccessGroupType.IDENTITY.value)])
        session.commit()
        project_mfid = project.unique_id
    original = resources_routes.deletion_summary
    deletion_holds_lock = threading.Event()

    def slow_summary(*args, **kwargs):
        summary = original(*args, **kwargs)
        deletion_holds_lock.set()
        time.sleep(0.5)
        return summary
    monkeypatch.setattr(resources_routes, "deletion_summary", slow_summary)
    auth_as("admin", platform_role=PlatformRole.ADMIN)
    client = TestClient(app)

    def request_deletion():
        return client.post(f"/resources/{project_mfid}/delete", params={"reason": "x"}).status_code

    def create_dataset():
        deletion_holds_lock.wait(5)
        response = client.post("/datasets", json={"dataset_name": "late", "project_mfid": project_mfid})
        return response.status_code, response.json().get("detail")

    with ThreadPoolExecutor(2) as pool:
        deletion, creation = (future.result() for future in [pool.submit(request_deletion), pool.submit(create_dataset)])

    with Session(db_engine) as session:
        assigned = session.exec(select(Dataset).where(Dataset.project_mfid == project_mfid)).all()
    assert deletion == 200
    assert creation[0] == 409 and creation[1]["code"] == "pending_deletion", creation
    assert assigned == []


def test_metadata_search_member_affiliation_narrows_only_datasets_and_samples(db_engine, monkeypatch):
    from app.tables import AccessGroup, Dataset, Instrument, ResourceACL, Sample
    from app.models.query_params import ResourceAffiliation
    from app.auth.permissions import PUBLIC_GROUP_NAME, AccessGroupType, GroupMembership, Role
    with Session(db_engine) as session:
        public = session.exec(select(AccessGroup).where(AccessGroup.group_name == PUBLIC_GROUP_NAME)).one()
        project = AccessGroup(group_name="my-project", group_type=AccessGroupType.PROJECT.value)
        session.add(project)
        session.flush()
        records = {"ds-public-only": "dataset", "ds-public-mine": "dataset", "ds-mine": "dataset", "sm-public-only": "sample", "inst-public": "instrument"}
        for mfid, kind in records.items():
            session.add(Resource(mfid=mfid, resource_type=kind))
            if kind == "dataset":
                session.add(Dataset(unique_id=mfid, dataset_name=mfid))
            elif kind == "sample":
                session.add(Sample(unique_id=mfid, sample_name=mfid))
            else:
                session.add(Instrument(unique_id=mfid, instrument_id=mfid, instrument_name=mfid, owner="0000-0008-0000-0009", location="lab", manufacturer="m", model="m", other_id="o", other_id_source="o", description="d", instrument_type="t"))
            session.add(ScientificMetadataBinary(unique_id=mfid, scientific_metadata={"material": "perovskite"}))
            if "public" in mfid:
                session.add(ResourceACL(mfid=mfid, accessgroup_id=public.id, read=True, write=False, permission="viewer"))
            if "mine" in mfid:
                session.add(ResourceACL(mfid=mfid, accessgroup_id=project.id, read=True, write=True, permission="admin"))
        session.commit()
        caller = Principal(user_id="0000-0008-0000-0001", groups=(
            GroupMembership(id=public.id, group_name=PUBLIC_GROUP_NAME, role=Role.VIEWER),
            GroupMembership(id=project.id, group_name="my-project", role=Role.EDITOR),
        ))

    def found(affiliation):
        return sorted(item.unique_id for item in resources_routes.search_resource_metadata_v2(caller, "perovskite", 20, affiliation).items)

    assert found(None) == sorted(records)
    assert found([ResourceAffiliation.MEMBER]) == ["ds-mine", "ds-public-mine", "inst-public"]


@pytest.mark.parametrize("route", ["keyword", "dataset sample", "dataset child", "sample child"])
def test_simultaneous_first_keyword_or_link_both_succeed(db_engine, monkeypatch, auth_as, route):
    from fastapi.testclient import TestClient
    from app.api.main import app
    from app.api.routes import datasets as dataset_routes, samples as sample_routes
    from app.tables import Dataset, DatasetKeywordLink, DatasetLink, DatasetSampleLink, Sample, SampleLink
    with Session(db_engine) as session:
        records = [Dataset(dataset_name="parent"), Dataset(dataset_name="child"), Sample(sample_name="parent"), Sample(sample_name="child")]
        session.add_all(records)
        session.flush()
        session.add_all([Resource(mfid=record.unique_id, resource_type="dataset" if isinstance(record, Dataset) else "sample") for record in records])
        session.commit()
        dataset, child_dataset, sample, child_sample = (record.unique_id for record in records)
    path, table = {
        "keyword": (f"/datasets/{dataset}/keywords?keyword=perovskite", DatasetKeywordLink),
        "dataset sample": (f"/datasets/{dataset}/samples/{sample}", DatasetSampleLink),
        "dataset child": (f"/datasets/{dataset}/children/{child_dataset}", DatasetLink),
        "sample child": (f"/samples/{sample}/children/{child_sample}", SampleLink),
    }[route]
    for module in (dataset_routes, sample_routes):
        def slow_touch(session, mfid, original=module.touch_resource_modification_time):
            time.sleep(0.3)
            return original(session, mfid)
        monkeypatch.setattr(module, "touch_resource_modification_time", slow_touch)
    auth_as("admin", platform_role=PlatformRole.ADMIN)
    client = TestClient(app)

    with ThreadPoolExecutor(2) as pool:
        statuses = [future.result() for future in [pool.submit(lambda: client.post(path).status_code) for _ in range(2)]]

    assert statuses == [200, 200]
    with Session(db_engine) as session:
        assert len(session.exec(select(table)).all()) == 1
