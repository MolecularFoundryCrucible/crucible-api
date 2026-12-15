
import pytest
from fastapi import BackgroundTasks
from pydantic import ValidationError
from sqlmodel import Session, select

from app.api.routes.datasets import create_dataset
from app.api.routes.samples import create_sample
from app.tables import AccessGroup, Dataset, ResourceACL, Sample
from app.models.datasets import DatasetCreate
from app.models.samples import SampleCreate
from app.auth.permissions import PlatformRole, Principal, PUBLIC_GROUP_NAME, Role


SERVICE_ACCOUNT_ID = "0tkn2knjast3h0008nyq9zps2c"


def _permission(session, mfid, group_name):
    return session.exec(select(ResourceACL.permission).join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id).where(
        ResourceACL.mfid == mfid, AccessGroup.group_name == group_name)).one()


@pytest.mark.parametrize(
    ("model", "payload"),
    [
        (DatasetCreate, {"owner": "owner", "owner_orcid": "0000-0001"}),
        (SampleCreate, {"sample_name": "sample", "owner": "owner", "owner_orcid": "0000-0001"}),
        (DatasetCreate, {"owner_user_id": 1}),
        (SampleCreate, {"sample_name": "sample", "owner_user_id": 1}),
    ],
)
def test_create_owner_schema_rejects_ambiguous_or_internal_fields(model, payload):
    with pytest.raises(ValidationError):
        model.model_validate(payload)


@pytest.mark.parametrize("model", [DatasetCreate, SampleCreate])
def test_owner_orcid_is_deprecated_in_create_schema(model):
    schema = model.model_json_schema()
    assert schema["properties"]["owner_orcid"]["deprecated"] is True


def test_service_account_defaults_to_sample_owner_and_uses_generated_mfid_for_public_acl(db_engine, make):
    owner = make.service_account(unique_id=SERVICE_ACCOUNT_ID)

    response = create_sample(
        Principal(user_id=SERVICE_ACCOUNT_ID, internal_user_id=owner.id, is_service_account=True),
        SampleCreate(sample_name="service-account-owned", public=True),
        BackgroundTasks(),
    )

    with Session(db_engine) as session:
        sample = session.exec(select(Sample).where(Sample.unique_id == response.unique_id)).one()
        assert sample.owner_user_id == owner.id
        assert _permission(session, response.unique_id, SERVICE_ACCOUNT_ID) == Role.OWNER.db_value
        assert _permission(session, response.unique_id, PUBLIC_GROUP_NAME) == Role.VIEWER.db_value


def test_dataset_owner_reference_resolves_to_canonical_identity(db_engine, make):
    owner = make.person("dataset-owner", unique_id="0000-0001-6402-3752")

    response = create_dataset(
        Principal(
            user_id=SERVICE_ACCOUNT_ID,
            platform_role=PlatformRole.CONTRIBUTOR,
            is_service_account=True,
        ),
        DatasetCreate(dataset_name="owned-by-reference", owner="dataset-owner"),
        BackgroundTasks(),
    )

    with Session(db_engine) as session:
        dataset = session.exec(select(Dataset).where(Dataset.unique_id == response.unique_id)).one()
        assert dataset.owner_user_id == owner.id
        assert _permission(session, response.unique_id, owner.unique_id) == Role.OWNER.db_value
