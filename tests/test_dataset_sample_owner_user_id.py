from sqlmodel import Session

from app.tables import UserIdentity, Dataset, Resource, Sample, User
from app.auth.permissions import PlatformRole

OLD = "0000-0002-1825-0097"
NEW = "0tmnyhfztdwc1000w2kspzsnh9"


def _seed(db_engine):
    with Session(db_engine) as session:
        user = User(unique_id=OLD, first_name="Ada", last_name="Lovelace", email="Ada@Example.com", username="ada")
        session.add(user)
        session.flush()
        session.add(UserIdentity(user_id=user.id, issuer="https://orcid.org", subject=OLD))
        session.add_all([
            Dataset(unique_id="ds-owned", dataset_name="owned", owner_user_id=user.id),
            Dataset(unique_id="ds-ghost", dataset_name="ghost"),
            Sample(unique_id="sa-owned", sample_name="owned", owner_user_id=user.id),
            Resource(mfid="ds-owned", resource_type="dataset"),
            Resource(mfid="ds-ghost", resource_type="dataset"),
            Resource(mfid="sa-owned", resource_type="sample"),
        ])
        session.commit()
        user.unique_id = NEW
        session.commit()


def _ids(response):
    return sorted(item["unique_id"] for item in response.json()["items"])


def test_dataset_and_sample_owners_follow_the_person(client, db_engine, auth_as):
    _seed(db_engine)
    auth_as("viewer", platform_role=PlatformRole.ADMIN)
    datasets = {item["unique_id"]: item for item in client.get("/datasets", params={"include_owner": "true"}).json()["items"]}
    assert (datasets["ds-owned"]["owner_orcid"], datasets["ds-owned"]["owner"]["unique_id"]) == (OLD, NEW)
    assert (datasets["ds-ghost"]["owner_orcid"], datasets["ds-ghost"]["owner"]) == (None, None)
    assert client.get("/resources/ds-owned").json()["owner_orcid"] == OLD
    assert client.get("/resources/sa-owned").json()["owner_orcid"] == OLD
    assert [item["owner_orcid"] for item in client.get("/samples").json()["items"]] == [OLD]


def test_owner_filters_take_an_id_username_or_email(client, db_engine, auth_as):
    _seed(db_engine)
    auth_as("viewer", platform_role=PlatformRole.ADMIN)
    for reference in (NEW, OLD, "ada", "ADA", "ada@example.com"):
        assert _ids(client.get("/datasets", params={"owner_id": reference})) == ["ds-owned"], reference
        assert _ids(client.get("/samples", params={"owner_id": reference})) == ["sa-owned"], reference
    for nobody in ("0000-0009-0000-0009", "someone", "nobody@example.com"):
        assert _ids(client.get("/datasets", params={"owner_id": nobody})) == [], nobody
    assert _ids(client.get("/datasets", params={"owner_is_null": "true"})) == ["ds-ghost"]
    assert _ids(client.get("/datasets", params={"owner_orcid": "ada"})) == ["ds-owned"]


def test_owner_facet_groups_by_the_current_unique_id(client, db_engine, auth_as):
    _seed(db_engine)
    auth_as("viewer", platform_role=PlatformRole.ADMIN)
    buckets = client.get("/datasets/facets", params={"field": "owner"}).json()["items"]
    assert {(bucket["value"], bucket["count"]) for bucket in buckets} == {(NEW, 1), (None, 1)}
    owned = next(bucket for bucket in buckets if bucket["value"] == NEW)
    assert (owned["label"], owned["owner"]["username"]) == ("Ada Lovelace", "ada")
    assert client.get("/datasets/facets", params={"field": "owner", "owner_id": "ada"}).json()["items"][0]["count"] == 1

