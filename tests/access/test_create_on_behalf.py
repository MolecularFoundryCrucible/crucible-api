"""POST /datasets and POST /samples: platform contributors and administrators
may create in any project, owned by themselves or anyone. Every other caller
may create only records they own, and needs >= contributor standing in the
target project.
"""
import pytest
from sqlmodel import Session, select

from app.tables import Dataset, Sample
from app.auth.permissions import PlatformRole, Role


@pytest.fixture
def project(make):
    """A project led by someone else, with members as (person, role) pairs."""
    lead = make.person("lead")
    return lambda project_id, *members: make.project(project_id, owner=lead, members=members)


def _owner_id(db_engine, table, name):
    column = table.dataset_name if table is Dataset else table.sample_name
    with Session(db_engine) as session:
        return session.exec(select(table.owner_user_id).where(column == name)).one()


class TestCreateDataset:
    def test_self_service_with_standing_succeeds(self, client, make, act_as, project):
        caller = make.person("caller")
        project("proj_x", (caller, Role.CONTRIBUTOR))
        act_as(caller)
        resp = client.post("/datasets", json={"dataset_name": "d1", "project_id": "proj_x"})
        assert resp.status_code == 200, resp.text

    def test_self_service_without_standing_is_rejected(self, client, make, act_as, project):
        caller = make.person("caller")
        project("proj_y", (caller, Role.VIEWER))
        act_as(caller)
        resp = client.post("/datasets", json={"dataset_name": "d2", "project_id": "proj_y"})
        assert resp.status_code == 403

    def test_create_on_behalf_checks_the_named_owner_not_the_caller(self, client, db_engine, make, act_as, project):
        """The instrument SA workflow: the caller (SA) needs no standing in
        the project at all -- only the named owner's standing is checked."""
        researcher = make.person("researcher")
        project("proj_z", (researcher, Role.CONTRIBUTOR))
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={
            "dataset_name": "d3", "project_id": "proj_z", "owner_orcid": researcher.unique_id,
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d3") == researcher.id

    def test_platform_contributor_may_create_for_a_non_member(self, client, db_engine, make, act_as, project):
        owner = make.person("owner")
        project("proj_w")
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={
            "dataset_name": "d4", "project_id": "proj_w", "owner_orcid": owner.unique_id,
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d4") == owner.id

    def test_service_account_may_create_its_own_dataset_in_a_project_it_is_not_in(self, client, db_engine, make, act_as, project):
        sa = make.service_account("sa")
        project("proj_sa_own")
        act_as(sa)
        resp = client.post("/datasets", json={"dataset_name": "d4a", "project_id": "proj_sa_own"})
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d4a") == sa.id

    def test_no_project_and_different_owner_is_rejected(self, client, make, act_as):
        owner = make.person("owner")
        act_as(make.person("caller"))
        resp = client.post("/datasets", json={"dataset_name": "d5", "owner_orcid": owner.unique_id})
        assert resp.status_code == 403

    def test_human_cannot_create_for_another_project_member(self, client, make, act_as, project):
        researcher = make.person("researcher")
        project("proj_human_dataset", (researcher, Role.CONTRIBUTOR))
        act_as(make.person("caller"))
        resp = client.post("/datasets", json={
            "dataset_name": "d5b",
            "project_id": "proj_human_dataset",
            "owner_orcid": researcher.unique_id,
        })
        assert resp.status_code == 403

    def test_no_project_self_owned_is_allowed(self, client, make, act_as):
        act_as(make.person("caller"))
        resp = client.post("/datasets", json={"dataset_name": "d6"})
        assert resp.status_code == 200, resp.text

    def test_platform_admin_bypasses_the_check(self, client, make, act_as, project):
        """The admin bypass is for standing verification, not referential
        integrity -- the named project still has to be real."""
        owner = make.person("owner")
        project("proj_admin_bypass")
        act_as(make.person("padmin", platform_role=PlatformRole.ADMIN))
        resp = client.post("/datasets", json={
            "dataset_name": "d7", "project_id": "proj_admin_bypass", "owner_orcid": owner.unique_id,
        })
        assert resp.status_code == 200, resp.text

    def test_nonexistent_project_id_is_404_even_for_platform_admin(self, client, make, act_as):
        """project_mfid is a real FK now -- a bogus project_id can't slip
        through even under the admin standing-check bypass."""
        owner = make.person("owner")
        act_as(make.person("padmin", platform_role=PlatformRole.ADMIN))
        resp = client.post("/datasets", json={
            "dataset_name": "d7b", "project_id": "no_such_project", "owner_orcid": owner.unique_id,
        })
        assert resp.status_code == 404

    def test_service_account_no_project_and_different_owner_is_allowed(self, client, db_engine, make, act_as):
        owner = make.person("owner")
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={"dataset_name": "d8", "owner_orcid": owner.unique_id})
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d8") == owner.id

    def test_service_account_no_project_and_nonexistent_owner_is_rejected(self, client, make, act_as):
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={"dataset_name": "d9", "owner_orcid": "0000-0009"})
        assert resp.status_code == 404


class TestCreateSample:
    def test_self_service_without_standing_is_rejected(self, client, make, act_as, project):
        caller = make.person("caller")
        project("proj_s", (caller, Role.VIEWER))
        act_as(caller)
        resp = client.post("/samples", json={"sample_name": "s1", "project_id": "proj_s"})
        assert resp.status_code == 403
        assert resp.json()["detail"] == f"Caller '{caller.unique_id}' must be contributor or above in project 'proj_s' to create there"

    def test_human_platform_contributor_may_create_its_own_sample_in_any_project(self, client, make, act_as, project):
        project("proj_s_any")
        act_as(make.person("caller", platform_role=PlatformRole.CONTRIBUTOR))
        resp = client.post("/samples", json={"sample_name": "s1a", "project_id": "proj_s_any"})
        assert resp.status_code == 200, resp.text

    def test_platform_contributor_may_create_a_sample_for_a_non_member(self, client, db_engine, make, act_as, project):
        owner = make.person("owner")
        project("proj_s_other")
        act_as(make.service_account("sa"))
        resp = client.post("/samples", json={"sample_name": "s1c", "project_id": "proj_s_other", "owner_orcid": owner.unique_id})
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Sample, "s1c") == owner.id

    def test_create_on_behalf_checks_the_named_owner(self, client, db_engine, make, act_as, project):
        researcher = make.person("researcher")
        project("proj_t", (researcher, Role.CONTRIBUTOR))
        act_as(make.service_account("sa"))
        resp = client.post("/samples", json={
            "sample_name": "s2", "project_id": "proj_t", "owner_orcid": researcher.unique_id,
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Sample, "s2") == researcher.id

    def test_create_sample_with_project_id_sets_project_mfid(self, client, db_engine, make, act_as, project):
        researcher = make.person("researcher")
        proj = project("proj_mfid_s", (researcher, Role.CONTRIBUTOR))
        act_as(researcher)
        resp = client.post("/samples", json={"sample_name": "s2b", "project_id": "proj_mfid_s"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            samp = session.exec(select(Sample).where(Sample.sample_name == "s2b")).one()
            assert samp.project_mfid == proj.unique_id

    def test_create_sample_with_project_mfid_sets_canonical_project(self, client, db_engine, make, act_as, project):
        researcher = make.person("researcher")
        project_mfid = project("proj_mfid_only_s", (researcher, Role.CONTRIBUTOR)).unique_id
        act_as(researcher)
        resp = client.post("/samples", json={
            "sample_name": "s2-mf-only",
            "project_mfid": project_mfid,
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["project_id"] == "proj_mfid_only_s"
        assert resp.json()["project"]["unique_id"] == project_mfid

        with Session(db_engine) as session:
            sample = session.exec(select(Sample).where(
                Sample.sample_name == "s2-mf-only"
            )).one()
            assert sample.project_mfid == project_mfid

    def test_create_sample_with_nonexistent_project_id_is_404_for_platform_admin(self, client, make, act_as):
        act_as(make.person("padmin", platform_role=PlatformRole.ADMIN))
        resp = client.post("/samples", json={"sample_name": "s2c", "project_id": "no-such-project"})
        assert resp.status_code == 404

    def test_no_project_and_different_owner_is_rejected(self, client, make, act_as):
        owner = make.person("owner")
        act_as(make.person("caller"))
        resp = client.post("/samples", json={"sample_name": "s3", "owner_orcid": owner.unique_id})
        assert resp.status_code == 403

    def test_human_cannot_create_for_another_project_member(self, client, make, act_as, project):
        researcher = make.person("researcher")
        project("proj_human_sample", (researcher, Role.CONTRIBUTOR))
        act_as(make.person("caller"))
        resp = client.post("/samples", json={
            "sample_name": "s3b",
            "project_id": "proj_human_sample",
            "owner_orcid": researcher.unique_id,
        })
        assert resp.status_code == 403

    def test_service_account_no_project_and_different_owner_is_allowed(self, client, db_engine, make, act_as):
        owner = make.person("owner")
        act_as(make.service_account("sa"))
        resp = client.post("/samples", json={"sample_name": "s4", "owner_orcid": owner.unique_id})
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Sample, "s4") == owner.id

    def test_service_account_no_project_and_nonexistent_owner_is_rejected(self, client, make, act_as):
        act_as(make.service_account("sa"))
        resp = client.post("/samples", json={"sample_name": "s5", "owner_orcid": "0000-0015"})
        assert resp.status_code == 404


class TestCreateOnBehalfByIdentifier:
    """The owner field is the flexible superset of owner_orcid: same
    create-on-behalf authorization, but accepts an ORCID, username, or
    email, resolved server-side via resolve_user_by_identifier."""

    def test_dataset_owner_by_email_resolves_and_checks_standing(self, client, db_engine, make, act_as, project):
        researcher = make.person("researcher", email="researcher@x.com")
        project("proj_id_1", (researcher, Role.CONTRIBUTOR))
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={
            "dataset_name": "d20", "project_id": "proj_id_1", "owner": "researcher@x.com",
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d20") == researcher.id

    def test_dataset_owner_by_username_resolves(self, client, db_engine, make, act_as, project):
        researcher = make.person("dsowner")
        project("proj_id_2", (researcher, Role.CONTRIBUTOR))
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={
            "dataset_name": "d21", "project_id": "proj_id_2", "owner": "dsowner",
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Dataset, "d21") == researcher.id

    def test_owner_without_standing_is_allowed_for_platform_contributors(self, client, make, act_as, project):
        make.person("owner", email="owner@x.com")
        project("proj_id_3")
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={
            "dataset_name": "d22", "project_id": "proj_id_3", "owner": "owner@x.com",
        })
        assert resp.status_code == 200, resp.text

    def test_owner_and_owner_orcid_together_is_rejected(self, client, make, act_as):
        owner = make.person("owner", email="owner@x.com")
        act_as(make.person("caller"))
        resp = client.post("/datasets", json={
            "dataset_name": "d23", "owner": "owner@x.com", "owner_orcid": owner.unique_id,
        })
        assert resp.status_code == 422

    def test_unresolvable_owner_is_404(self, client, make, act_as):
        act_as(make.service_account("sa"))
        resp = client.post("/datasets", json={"dataset_name": "d24", "owner": "nobody@x.com"})
        assert resp.status_code == 404

    def test_sample_owner_by_email_resolves(self, client, db_engine, make, act_as, project):
        researcher = make.person("researcher", email="researcher@x.com")
        project("proj_id_4", (researcher, Role.CONTRIBUTOR))
        act_as(make.service_account("sa"))
        resp = client.post("/samples", json={
            "sample_name": "s20", "project_id": "proj_id_4", "owner": "researcher@x.com",
        })
        assert resp.status_code == 200, resp.text
        assert _owner_id(db_engine, Sample, "s20") == researcher.id

    def test_sample_owner_and_owner_orcid_together_is_rejected(self, client, make, act_as):
        owner = make.person("owner", email="owner@x.com")
        act_as(make.person("caller"))
        resp = client.post("/samples", json={
            "sample_name": "s21", "owner": "owner@x.com", "owner_orcid": owner.unique_id,
        })
        assert resp.status_code == 422
