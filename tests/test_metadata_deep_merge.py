"""PATCH /resources/{mfid}/metadata merges nested objects key by key; any other value replaces."""
import pytest
from sqlmodel import Session, select

from app.api.routes import resources as resources_routes
from app.api.routes.resources import merge_metadata
from app.tables import AccessGroup, Dataset, Resource, ResourceACL, Sample, ScientificMetadataBinary
from app.utils.permissions import Role


@pytest.fixture
def records(client, db_engine, auth_as, monkeypatch):
    with Session(db_engine) as session:
        session.add(AccessGroup(id=1, group_name="test_group"))
        session.add_all([
            Resource(mfid="ds-merge", resource_type="dataset"),
            Dataset(unique_id="ds-merge", dataset_name="merge"),
            ResourceACL(mfid="ds-merge", accessgroup_id=1, read=True, write=True, permission=Role.OWNER.db_value),
            Resource(mfid="samp-merge", resource_type="sample"),
            Sample(unique_id="samp-merge", sample_name="merge"),
            ResourceACL(mfid="samp-merge", accessgroup_id=1, read=True, write=True, permission=Role.OWNER.db_value),
        ])
        session.commit()
    auth_as("0000-0005-0000-0003", groups=[("test_group", 1, Role.OWNER)])
    written = []
    monkeypatch.setattr(resources_routes, "write_metadata", lambda mfid, metadata, actor, action: written.append((mfid, metadata, action)))
    return client, written


def stored(db_engine, mfid="ds-merge"):
    with Session(db_engine) as session:
        return session.exec(select(ScientificMetadataBinary).where(ScientificMetadataBinary.unique_id == mfid)).one().scientific_metadata


def patch(client, body, mfid="ds-merge"):
    response = client.patch(f"/resources/{mfid}/metadata", json=body)
    assert response.status_code == 200, response.text
    return response.json()["scientific_metadata"]


def test_nested_objects_merge(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"a": {"x": 1}})
    assert patch(client, {"a": {"y": 2}}) == {"a": {"x": 1, "y": 2}}
    assert stored(db_engine) == {"a": {"x": 1, "y": 2}}


def test_sequential_patches_under_one_block_both_survive(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"instrument": "gc", "gc_chromatograms": {}})
    patch(client, {"gc_chromatograms": {"run1.ASC": {"peaks": [1, 2], "injection_volume_uL": None}}})
    patch(client, {"gc_chromatograms": {"run2.ASC": {"peaks": [3]}}})
    assert stored(db_engine) == {
        "instrument": "gc",
        "gc_chromatograms": {
            "run1.ASC": {"peaks": [1, 2], "injection_volume_uL": None},
            "run2.ASC": {"peaks": [3]},
        },
    }


def test_merge_reaches_every_depth(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"a": {"b": {"c": {"keep": 1, "change": 1}}}})
    patch(client, {"a": {"b": {"c": {"change": 2, "add": 3}}}})
    assert stored(db_engine) == {"a": {"b": {"c": {"keep": 1, "change": 2, "add": 3}}}}


def test_lists_replace_lists(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"block": {"values": [1, 2, 3], "other": 1}})
    patch(client, {"block": {"values": [9]}})
    assert stored(db_engine) == {"block": {"values": [9], "other": 1}}


def test_scalar_and_object_replace_each_other(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"to_scalar": {"x": 1}, "to_object": 5, "to_list": {"x": 1}})
    patch(client, {"to_scalar": "flat", "to_object": {"y": 2}, "to_list": [1]})
    assert stored(db_engine) == {"to_scalar": "flat", "to_object": {"y": 2}, "to_list": [1]}


def test_null_replaces_the_value_and_keeps_siblings(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"top": 1, "block": {"volume": 2.5, "unit": "uL"}})
    patch(client, {"top": None, "block": {"volume": None}})
    assert stored(db_engine) == {"top": None, "block": {"volume": None, "unit": "uL"}}


def test_null_object_is_stored_as_null(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"block": {"x": 1}, "keep": True})
    patch(client, {"block": None})
    assert stored(db_engine) == {"block": None, "keep": True}


def test_top_level_non_object_values_behave_as_before(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"name": "old", "count": 1, "tags": ["a"]})
    patch(client, {"name": "new", "tags": ["b"], "added": 0})
    assert stored(db_engine) == {"name": "new", "count": 1, "tags": ["b"], "added": 0}


def test_patch_without_stored_metadata_creates_it(records, db_engine):
    client, _ = records
    assert patch(client, {"a": {"x": 1}}) == {"a": {"x": 1}}


def test_overwrite_still_replaces_nested_objects(records, db_engine):
    client, _ = records
    client.post("/resources/ds-merge/metadata", json={"a": {"x": 1}, "b": 1})
    response = client.post("/resources/ds-merge/metadata", params={"overwrite": True}, json={"a": {"y": 2}})
    assert response.status_code == 200, response.text
    assert stored(db_engine) == {"a": {"y": 2}}


def test_samples_share_the_merge(records, db_engine):
    client, _ = records
    client.post("/resources/samp-merge/metadata", json={"chips": {"c1": {"ok": True}}})
    patch(client, {"chips": {"c2": {"ok": False}}}, mfid="samp-merge")
    assert stored(db_engine, "samp-merge") == {"chips": {"c1": {"ok": True}, "c2": {"ok": False}}}


def test_record_bucket_receives_the_merged_document(records, db_engine):
    client, written = records
    client.post("/resources/ds-merge/metadata", json={"a": {"x": 1}})
    patch(client, {"a": {"y": 2}})
    assert written[-1] == ("ds-merge", {"a": {"x": 1, "y": 2}}, "update")


def test_merge_does_not_change_its_inputs():
    stored_doc = {"a": {"x": 1, "deep": {"k": 1}}, "b": [1]}
    updates = {"a": {"deep": {"k": 2}}, "b": [2]}
    merged = merge_metadata(stored_doc, updates)
    assert merged == {"a": {"x": 1, "deep": {"k": 2}}, "b": [2]}
    assert stored_doc == {"a": {"x": 1, "deep": {"k": 1}}, "b": [1]}
    assert updates == {"a": {"deep": {"k": 2}}, "b": [2]}
