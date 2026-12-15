"""PATCH /resources/{mfid}/metadata merges nested objects; If-Match refuses a write over a newer document."""
import pytest
from sqlmodel import Session, select

from app.api.routes import resources as resources_routes
from app.auth.permissions import Role
from app.tables import AccessGroup, Dataset, Resource, ResourceACL, ScientificMetadataBinary

DS = "ds-merge"
URL = f"/resources/{DS}/metadata"


@pytest.fixture
def records(client, db_engine, auth_as, monkeypatch):
    with Session(db_engine) as session:
        group = AccessGroup(group_name="test_group")
        session.add(group)
        session.flush()
        group_id = group.id
        session.add_all([
            Resource(mfid=DS, resource_type="dataset"),
            Dataset(unique_id=DS, dataset_name="merge"),
            ResourceACL(mfid=DS, accessgroup_id=group_id, read=True, write=True, permission=Role.OWNER.db_value),
        ])
        session.commit()
    auth_as("0000-0005-0000-0003", groups=[("test_group", group_id, Role.OWNER)])
    written = []
    monkeypatch.setattr(resources_routes, "write_metadata", lambda mfid, metadata, actor, action: written.append(metadata))
    return client, written


def stored(db_engine):
    with Session(db_engine) as session:
        return session.exec(select(ScientificMetadataBinary).where(ScientificMetadataBinary.unique_id == DS)).one().scientific_metadata


def test_patch_merges_nested_objects_and_replaces_other_values(records, db_engine):
    client, written = records
    client.post(URL, json={"gc_chromatograms": {"run1.ASC": {"peaks": [1, 2], "volume_uL": 2.5, "unit": "uL"}}, "tags": ["a"]})
    response = client.patch(URL, json={"gc_chromatograms": {"run1.ASC": {"peaks": [3], "volume_uL": None}, "run2.ASC": {"peaks": [4]}}, "tags": ["b"]})
    assert response.status_code == 200, response.text
    expected = {"gc_chromatograms": {"run1.ASC": {"peaks": [3], "volume_uL": None, "unit": "uL"}, "run2.ASC": {"peaks": [4]}}, "tags": ["b"]}
    assert stored(db_engine) == expected
    assert written[-1] == expected


def test_if_match_refuses_a_write_over_a_newer_document(records, db_engine):
    client, _ = records
    etag = client.post(URL, json={"a": {"x": 1}}).headers["ETag"]
    assert client.get(URL).headers["ETag"] == etag
    patched = client.patch(URL, json={"a": {"y": 2}}, headers={"If-Match": etag})
    assert patched.status_code == 200, patched.text

    stale = client.post(URL, params={"overwrite": True}, json={"a": {}}, headers={"If-Match": etag})
    assert (stale.status_code, stale.json()["detail"]["code"], stale.json()["detail"]["etag"]) == (412, "etag_mismatch", patched.headers["ETag"])
    assert stored(db_engine) == {"a": {"x": 1, "y": 2}}

    replaced = client.post(URL, params={"overwrite": True}, json={"a": {}}, headers={"If-Match": patched.headers["ETag"]})
    assert replaced.status_code == 200, replaced.text
    assert stored(db_engine) == {"a": {}}
