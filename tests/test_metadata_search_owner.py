import pytest
from fastapi import HTTPException
from sqlmodel import Session

import app.api.routes.resources as resources_routes
from app.tables import (
    AccessGroup, Dataset, Instrument, Project, Resource, Sample, ScientificMetadataBinary, User, UserAccessGroupLink,
)
from app.auth.permissions import PlatformRole, Principal

ADMIN = Principal(user_id="admin", platform_role=PlatformRole.ADMIN)


def _seed(engine):
    with Session(engine) as session:
        def add(row):
            session.add(row)
            session.flush()
            return row

        people = {name: add(User(unique_id=name, username=name, first_name="T", last_name=name)) for name in ("alice", "bob")}
        for owner, mfid, model in (
            ("alice", "ds-a", Dataset), ("bob", "ds-b", Dataset),
            ("alice", "sa-a", Sample), ("bob", "inst-b", Instrument), ("alice", "proj-a", Project), ("bob", "proj-b", Project),
        ):
            kind = {Dataset: "dataset", Sample: "sample", Instrument: "instrument", Project: "project"}[model]
            add(Resource(mfid=mfid, resource_type=kind))
            if model is Dataset:
                add(Dataset(unique_id=mfid, dataset_name=mfid, owner_user_id=people[owner].id))
            elif model is Sample:
                add(Sample(unique_id=mfid, sample_name=mfid, owner_user_id=people[owner].id))
            elif model is Instrument:
                add(Instrument(unique_id=mfid, instrument_id=mfid, instrument_name=mfid, location="b30", owner_user_id=people[owner].id))
            else:
                add(Project(unique_id=mfid, project_id=mfid, organization="MF", title=mfid))
                group = add(AccessGroup(group_name=mfid, group_type="project"))
                add(UserAccessGroupLink(user_id=people[owner].id, accessgroup_id=group.id, role="owner"))
            add(ScientificMetadataBinary(unique_id=mfid, scientific_metadata={"note": "perovskite film"}))
        session.commit()


def test_metadata_search_filters_by_owner_across_record_types(db_engine):
    _seed(db_engine)

    def search(owner_ref):
        page = resources_routes.search_resource_metadata_v2(auth_res=ADMIN, q="perovskite", limit=20, affiliation=None, owner_ref=owner_ref)
        return sorted(item.unique_id for item in page.items)

    assert search(None) == ["ds-a", "ds-b", "inst-b", "proj-a", "proj-b", "sa-a"]
    assert search(["alice"]) == ["ds-a", "proj-a", "sa-a"]
    assert search(["bob", "alice"]) == ["ds-a", "ds-b", "inst-b", "proj-a", "proj-b", "sa-a"]
    assert search(["nobody"]) == []


def test_metadata_search_orders_equal_ranks_by_mfid_and_limits_the_query(db_engine):
    _seed(db_engine)

    def search(q):
        return resources_routes.search_resource_metadata_v2(auth_res=ADMIN, q=q, limit=20, affiliation=None, owner_ref=None)

    assert [item.unique_id for item in search("perovskite").items] == ["sa-a", "proj-b", "proj-a", "inst-b", "ds-b", "ds-a"]
    with pytest.raises(HTTPException) as refused:
        search(" ".join(f"term{i}" for i in range(11)))
    assert refused.value.status_code == 422
