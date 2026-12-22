from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Lock

import pytest
from sqlmodel import Session, select

from app.tables import AccessGroup, Dataset, Resource, ResourceACL, UploadSession, User, UserAccessGroupLink
from app.models.multipart import MultipartInitiate
from app.services.files.multipart import initiate, reserve
from app.auth.authentication import load_principal
from app.utils.multipart_config import MultipartStorageConfig
from tests.people import internal_id


@pytest.fixture(autouse=True)
def upload_dataset(db_engine):
    with Session(db_engine) as session:
        user = User(unique_id="owner", first_name="A", last_name="B", email="a@example.test")
        group = AccessGroup(group_name="owner-group")
        session.add_all([user, group, Resource(mfid="ds", resource_type="dataset"), Dataset(unique_id="ds", dataset_name="data")])
        session.commit()
        session.add(UserAccessGroupLink(user_id=user.id, accessgroup_id=group.id, role="owner"))
        session.add(ResourceACL(mfid="ds", accessgroup_id=group.id, permission="owner"))
        session.commit()


class SerialStorage:
    def __init__(self):
        self.lock = Lock()
        self.created = []

    def open_uploads(self, bucket, key):
        with self.lock:
            return list(self.created)

    def start_upload(self, bucket, key):
        with self.lock:
            self.created.append(f"provider-{len(self.created) + 1}")
            return self.created[-1]


def test_parallel_initiation_with_one_key_returns_one_session(db_engine):
    engine = db_engine
    config = MultipartStorageConfig(enabled=True)
    storage = SerialStorage()
    with Session(engine) as session:
        principal = load_principal(session, internal_id(session, "owner"))
    barrier = Barrier(2)

    def begin():
        barrier.wait(timeout=5)
        return initiate(engine, lambda store_id: storage, principal, "ds", MultipartInitiate(filename="data", size=1), "same-key", config)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: begin(), range(2)))
    assert results[0].upload_id == results[1].upload_id
    assert {result.state for result in results} == {"uploading"}
    with Session(engine) as session:
        upload = session.exec(select(UploadSession)).one()
        assert upload.provider_upload_id in storage.created


def test_parallel_filename_reservation_and_owner_quota(db_engine):
    from fastapi import HTTPException
    engine = db_engine
    config = replace(MultipartStorageConfig(), enabled=True, owner_sessions=1)
    with Session(engine) as session:
        principal = load_principal(session, internal_id(session, "owner"))
    barrier = Barrier(2)

    def begin(index):
        barrier.wait(timeout=5)
        try:
            reserve(engine, principal, "ds", MultipartInitiate(filename=f"data{index}", size=1), None, config)
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(begin, range(2))) == [200, 429]
    with Session(engine) as session:
        assert len(session.exec(select(UploadSession)).all()) == 1


def test_a_reservation_waiting_for_its_dataset_lets_others_reference_the_uploader(db_engine):
    """Deleting a dataset records who did it while holding the dataset, which needs a key lock on that user."""
    from tests.locks import run_while_held

    with Session(db_engine) as session:
        principal = load_principal(session, internal_id(session, "owner"))
    config = MultipartStorageConfig(enabled=True)
    upload = run_while_held(db_engine, [("SELECT 1 FROM dataset WHERE unique_id = 'ds' FOR UPDATE", {})],
                            lambda: reserve(db_engine, principal, "ds", MultipartInitiate(filename="data", size=1), None, config),
                            free=("SELECT 1 FROM \"user\" WHERE unique_id = 'owner' FOR KEY SHARE", {}))
    assert upload.dataset_mfid == "ds"
