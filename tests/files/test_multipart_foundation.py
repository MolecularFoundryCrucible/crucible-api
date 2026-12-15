from datetime import datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.tables import Dataset, Resource, UploadSession, User
from app.services.resources.deletion import _hard_delete_dataset
from app.utils.multipart_config import MultipartStorageConfig


def make_session(**kwargs):
    values = dict(dataset_mfid="ds", object_key="uploads/object", associated_file_name="data", owner_user_id="owner", user_id=1, expires_at=datetime(2000, 1, 1, tzinfo=timezone.utc), size=10)
    values.update(kwargs)
    return UploadSession(**{"store_id": "mf-storage-prod", **values})


def add_user(session):
    user = User(first_name="Up", last_name="Loader", unique_id="uploader")
    session.add(user)
    session.flush()
    return user.id


def test_legacy_inserts_and_new_idempotency(db_engine):
    with Session(db_engine) as session:
        user_id = add_user(session)
        session.add_all([make_session(user_id=user_id), make_session(user_id=user_id)])
        session.commit()
        assert all(row.protocol is None for row in session.exec(select(UploadSession)).all())
        session.add(make_session(user_id=user_id, protocol="gcs_xml_v1", state="initiating", idempotency_key="key"))
        session.commit()
        session.add(make_session(user_id=user_id, protocol="gcs_xml_v1", state="initiating", idempotency_key="key"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        session.add(make_session(user_id=user_id, protocol="gcs_xml_v1", state="initiating", idempotency_key="key", owner_user_id="other"))
        session.commit()


@pytest.mark.parametrize("changes", [{"state": None}, {"state": "unknown"}, {"part_count": 10001}, {"part_size": 0}])
def test_new_session_constraints(db_engine, changes):
    with Session(db_engine) as session:
        user_id = add_user(session)
        session.add(make_session(**(dict(user_id=user_id, protocol="gcs_xml_v1", state="initiating") | changes)))
        with pytest.raises(IntegrityError):
            session.commit()


def test_dataset_deletion_removes_all_upload_sessions_atomically(db_engine):
    with Session(db_engine) as session:
        user_id = add_user(session)
        resource = Resource(mfid="ds", resource_type="dataset")
        session.add(resource)
        session.add(Dataset(unique_id="ds", dataset_name="data"))
        session.add_all([make_session(user_id=user_id), make_session(user_id=user_id, protocol="gcs_xml_v1", state="uploading", provider_upload_id="provider-id")])
        session.commit()
        _hard_delete_dataset("ds", session, resource)
        session.rollback()
        assert len(session.exec(select(UploadSession)).all()) == 2
        _hard_delete_dataset("ds", session, resource)
        session.commit()
        assert session.exec(select(UploadSession)).all() == []


def test_config_defaults_and_explicit_storage():
    assert MultipartStorageConfig.from_env({}) == MultipartStorageConfig()
    with pytest.raises(ValueError):
        MultipartStorageConfig.from_env({"MULTIPART_UPLOAD_ENABLED": "yes"})
    assert MultipartStorageConfig.from_env({"MULTIPART_UPLOAD_ENABLED": "true"}).enabled
