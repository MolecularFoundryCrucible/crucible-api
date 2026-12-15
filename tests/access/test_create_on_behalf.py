"""POST /datasets and POST /samples: platform contributors and administrators
may create in any project, owned by themselves or anyone. Every other caller
may create only records they own, and needs >= contributor standing in the
target project.
"""
from sqlmodel import Session, select

from app.tables import AccessGroup, Dataset, Project, Sample, User, UserAccessGroupLink
from app.auth.permissions import AccessGroupType, PlatformRole, Role


def _user(session, orcid):
    u = User(first_name="T", last_name=orcid[-4:], email=f"{orcid}@x.com", unique_id=orcid)
    personal_group = AccessGroup(group_name=orcid, group_type=AccessGroupType.IDENTITY.value)
    session.add(u)
    session.add(personal_group)
    session.commit()
    session.refresh(u)
    session.refresh(personal_group)
    session.add(UserAccessGroupLink(
        user_id=u.id,
        accessgroup_id=personal_group.id,
        role="owner",
    ))
    session.commit()
    return u


def _project_with_group(session, proj_id, lead_orcid):
    if session.exec(select(User).where(User.unique_id == lead_orcid)).first() is None:
        session.add(User(first_name="L", last_name=lead_orcid[-4:], unique_id=lead_orcid))
        session.flush()
    proj = Project(project_id=proj_id, organization="LBNL")
    session.add(proj)
    session.commit()
    session.refresh(proj)
    ag = AccessGroup(group_name=proj.unique_id, group_type=AccessGroupType.PROJECT.value)
    session.add(ag)
    session.commit()
    session.refresh(ag)
    return ag


class TestCreateDataset:
    def test_self_service_with_standing_succeeds(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            caller = _user(session, "0000-0001")
            ag = _project_with_group(session, "proj_x", "0000-0001")
            session.add(UserAccessGroupLink(user_id=caller.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()
            ag_id = ag.id

        auth_as("0000-0001", groups=[("proj_x", ag_id, Role.CONTRIBUTOR)])
        resp = client.post("/datasets", json={"dataset_name": "d1", "project_id": "proj_x"})
        assert resp.status_code == 200, resp.text

    def test_self_service_without_standing_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0002")
            ag = _project_with_group(session, "proj_y", "0000-0002")
            session.commit()
            ag_id = ag.id

        auth_as("0000-0002", groups=[("proj_y", ag_id, Role.VIEWER)])
        resp = client.post("/datasets", json={"dataset_name": "d2", "project_id": "proj_y"})
        assert resp.status_code == 403

    def test_create_on_behalf_checks_the_named_owner_not_the_caller(self, client, db_engine, auth_as):
        """The instrument SA workflow: the caller (SA) needs no standing in
        the project at all — only the named owner's standing is checked."""
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0003")
            ag = _project_with_group(session, "proj_z", "0000-0003")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("sa-instrument-1", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={
            "dataset_name": "d3", "project_id": "proj_z", "owner_orcid": "0000-0003",
        })
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            ds = session.exec(select(Dataset).where(Dataset.dataset_name == "d3")).one()
            assert session.get(User, ds.owner_user_id).unique_id == "0000-0003"

    def test_platform_contributor_may_create_for_a_non_member(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0004")
            _project_with_group(session, "proj_w", "0000-0004")
            session.commit()

        auth_as("sa-instrument-2", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={
            "dataset_name": "d4", "project_id": "proj_w", "owner_orcid": "0000-0004",
        })
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            assert session.get(User, session.exec(select(Dataset).where(Dataset.dataset_name == "d4")).one().owner_user_id).unique_id == "0000-0004"

    def test_service_account_may_create_its_own_dataset_in_a_project_it_is_not_in(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "sa-own-dataset")
            _user(session, "0000-0004a")
            _project_with_group(session, "proj_sa_own", "0000-0004a")
            session.commit()

        auth_as("sa-own-dataset", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={"dataset_name": "d4a", "project_id": "proj_sa_own"})
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            assert session.get(User, session.exec(select(Dataset).where(Dataset.dataset_name == "d4a")).one().owner_user_id).unique_id == "sa-own-dataset"

    def test_no_project_and_different_owner_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0005")

        auth_as("sa-instrument-3", groups=[])
        resp = client.post("/datasets", json={"dataset_name": "d5", "owner_orcid": "0000-0005"})
        assert resp.status_code == 403

    def test_human_cannot_create_for_another_project_member(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0005a")
            _user(session, "0000-0005b")
            ag = _project_with_group(session, "proj_human_dataset", "0000-0005a")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("0000-0005b", groups=[])
        resp = client.post("/datasets", json={
            "dataset_name": "d5b",
            "project_id": "proj_human_dataset",
            "owner_orcid": "0000-0005a",
        })
        assert resp.status_code == 403

    def test_no_project_self_owned_is_allowed(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0006")

        auth_as("0000-0006", groups=[])
        resp = client.post("/datasets", json={"dataset_name": "d6"})
        assert resp.status_code == 200, resp.text

    def test_platform_admin_bypasses_the_check(self, client, db_engine, auth_as):
        """The admin bypass is for standing verification, not referential
        integrity — the named project still has to be real."""
        with Session(db_engine) as session:
            _user(session, "0000-0007")
            _project_with_group(session, "proj_admin_bypass", "0000-0007")

        auth_as("sa-admin", groups=[], platform_role=PlatformRole.ADMIN)
        resp = client.post("/datasets", json={
            "dataset_name": "d7", "project_id": "proj_admin_bypass", "owner_orcid": "0000-0007",
        })
        assert resp.status_code == 200, resp.text

    def test_nonexistent_project_id_is_404_even_for_platform_admin(self, client, db_engine, auth_as):
        """project_mfid is a real FK now — a bogus project_id can't slip
        through even under the admin standing-check bypass."""
        with Session(db_engine) as session:
            _user(session, "0000-0008x")

        auth_as("sa-admin-2", groups=[], platform_role=PlatformRole.ADMIN)
        resp = client.post("/datasets", json={
            "dataset_name": "d7b", "project_id": "no_such_project", "owner_orcid": "0000-0008x",
        })
        assert resp.status_code == 404

    def test_service_account_no_project_and_different_owner_is_allowed(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0008")

        auth_as("sa-instrument-5", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={"dataset_name": "d8", "owner_orcid": "0000-0008"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            ds = session.exec(select(Dataset).where(Dataset.dataset_name == "d8")).one()
            assert session.get(User, ds.owner_user_id).unique_id == "0000-0008"

    def test_service_account_no_project_and_nonexistent_owner_is_rejected(self, client, db_engine, auth_as):
        auth_as("sa-instrument-6", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={"dataset_name": "d9", "owner_orcid": "0000-0009"})
        assert resp.status_code == 404


class TestCreateSample:
    def test_self_service_without_standing_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0011")
            ag = _project_with_group(session, "proj_s", "0000-0011")
            session.commit()
            ag_id = ag.id

        auth_as("0000-0011", groups=[("proj_s", ag_id, Role.VIEWER)])
        resp = client.post("/samples", json={"sample_name": "s1", "project_id": "proj_s"})
        assert resp.status_code == 403
        assert resp.json()["detail"] == "Caller '0000-0011' must be contributor or above in project 'proj_s' to create there"

    def test_human_platform_contributor_may_create_its_own_sample_in_any_project(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0011a")
            _user(session, "0000-0011b")
            _project_with_group(session, "proj_s_any", "0000-0011b")
            session.commit()

        auth_as("0000-0011a", groups=[], platform_role=PlatformRole.CONTRIBUTOR)
        resp = client.post("/samples", json={"sample_name": "s1a", "project_id": "proj_s_any"})
        assert resp.status_code == 200, resp.text

    def test_platform_contributor_may_create_a_sample_for_a_non_member(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0011c")
            _project_with_group(session, "proj_s_other", "0000-0011c")
            session.commit()

        auth_as("sa-instrument-4b", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/samples", json={"sample_name": "s1c", "project_id": "proj_s_other", "owner_orcid": "0000-0011c"})
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            assert session.get(User, session.exec(select(Sample).where(Sample.sample_name == "s1c")).one().owner_user_id).unique_id == "0000-0011c"

    def test_create_on_behalf_checks_the_named_owner(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0012")
            ag = _project_with_group(session, "proj_t", "0000-0012")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("sa-instrument-4", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/samples", json={
            "sample_name": "s2", "project_id": "proj_t", "owner_orcid": "0000-0012",
        })
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            samp = session.exec(select(Sample).where(Sample.sample_name == "s2")).one()
            assert session.get(User, samp.owner_user_id).unique_id == "0000-0012"

    def test_create_sample_with_project_id_sets_project_mfid(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0012b")
            ag = _project_with_group(session, "proj_mfid_s", "0000-0012b")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("0000-0012b", groups=[])
        resp = client.post("/samples", json={"sample_name": "s2b", "project_id": "proj_mfid_s"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            samp = session.exec(select(Sample).where(Sample.sample_name == "s2b")).one()
            proj = session.exec(select(Project).where(Project.project_id == "proj_mfid_s")).one()
            assert samp.project_mfid == proj.unique_id

    def test_create_sample_with_project_mfid_sets_canonical_project(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0012c")
            ag = _project_with_group(session, "proj_mfid_only_s", "0000-0012c")
            project = session.exec(select(Project).where(
                Project.project_id == "proj_mfid_only_s"
            )).one()
            project_mfid = project.unique_id
            session.add(UserAccessGroupLink(
                user_id=researcher.id,
                accessgroup_id=ag.id,
                role="contributor",
            ))
            session.commit()

        auth_as("0000-0012c", groups=[])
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

    def test_create_sample_with_nonexistent_project_id_is_404_for_platform_admin(self, client, db_engine, auth_as):
        auth_as("sa-admin-3", groups=[], platform_role=PlatformRole.ADMIN)
        resp = client.post("/samples", json={"sample_name": "s2c", "project_id": "no-such-project"})
        assert resp.status_code == 404

    def test_no_project_and_different_owner_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0013")

        auth_as("sa-instrument-7", groups=[])
        resp = client.post("/samples", json={"sample_name": "s3", "owner_orcid": "0000-0013"})
        assert resp.status_code == 403

    def test_human_cannot_create_for_another_project_member(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0013a")
            _user(session, "0000-0013b")
            ag = _project_with_group(session, "proj_human_sample", "0000-0013a")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("0000-0013b", groups=[])
        resp = client.post("/samples", json={
            "sample_name": "s3b",
            "project_id": "proj_human_sample",
            "owner_orcid": "0000-0013a",
        })
        assert resp.status_code == 403

    def test_service_account_no_project_and_different_owner_is_allowed(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0014")

        auth_as("sa-instrument-8", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/samples", json={"sample_name": "s4", "owner_orcid": "0000-0014"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            samp = session.exec(select(Sample).where(Sample.sample_name == "s4")).one()
            assert session.get(User, samp.owner_user_id).unique_id == "0000-0014"

    def test_service_account_no_project_and_nonexistent_owner_is_rejected(self, client, db_engine, auth_as):
        auth_as("sa-instrument-9", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/samples", json={"sample_name": "s5", "owner_orcid": "0000-0015"})
        assert resp.status_code == 404


class TestCreateOnBehalfByIdentifier:
    """The owner field is the flexible superset of owner_orcid: same
    create-on-behalf authorization, but accepts an ORCID, username, or
    email, resolved server-side via resolve_user_by_identifier."""

    def test_dataset_owner_by_email_resolves_and_checks_standing(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0021")
            ag = _project_with_group(session, "proj_id_1", "0000-0021")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("sa-instrument-10", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={
            "dataset_name": "d20", "project_id": "proj_id_1", "owner": "0000-0021@x.com",
        })
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            ds = session.exec(select(Dataset).where(Dataset.dataset_name == "d20")).one()
            assert session.get(User, ds.owner_user_id).unique_id == "0000-0021"

    def test_dataset_owner_by_username_resolves(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = User(first_name="U", last_name="Name", email="uname@x.com",
                              unique_id="0000-0022", username="dsowner")
            session.add(researcher)
            personal_group = AccessGroup(
                group_name="0000-0022",
                group_type=AccessGroupType.IDENTITY.value,
            )
            session.add(personal_group)
            ag = _project_with_group(session, "proj_id_2", "0000-0022")
            session.commit()
            session.refresh(researcher)
            session.refresh(personal_group)
            session.add(UserAccessGroupLink(
                user_id=researcher.id,
                accessgroup_id=personal_group.id,
                role="owner",
            ))
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("sa-instrument-11", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={
            "dataset_name": "d21", "project_id": "proj_id_2", "owner": "dsowner",
        })
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            ds = session.exec(select(Dataset).where(Dataset.dataset_name == "d21")).one()
            assert session.get(User, ds.owner_user_id).unique_id == "0000-0022"

    def test_owner_without_standing_is_allowed_for_platform_contributors(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0023")
            _project_with_group(session, "proj_id_3", "0000-0023")
            session.commit()

        auth_as("sa-instrument-12", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={
            "dataset_name": "d22", "project_id": "proj_id_3", "owner": "0000-0023@x.com",
        })
        assert resp.status_code == 200, resp.text

    def test_owner_and_owner_orcid_together_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0024")

        auth_as("sa-instrument-13", groups=[])
        resp = client.post("/datasets", json={
            "dataset_name": "d23", "owner": "0000-0024@x.com", "owner_orcid": "0000-0024",
        })
        assert resp.status_code == 422

    def test_unresolvable_owner_is_404(self, client, db_engine, auth_as):
        auth_as("sa-instrument-14", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/datasets", json={"dataset_name": "d24", "owner": "nobody@x.com"})
        assert resp.status_code == 404

    def test_sample_owner_by_email_resolves(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            researcher = _user(session, "0000-0025")
            ag = _project_with_group(session, "proj_id_4", "0000-0025")
            session.add(UserAccessGroupLink(user_id=researcher.id, accessgroup_id=ag.id, role="contributor"))
            session.commit()

        auth_as("sa-instrument-15", groups=[], platform_role=PlatformRole.CONTRIBUTOR, is_service_account=True)
        resp = client.post("/samples", json={
            "sample_name": "s20", "project_id": "proj_id_4", "owner": "0000-0025@x.com",
        })
        assert resp.status_code == 200, resp.text
        with Session(db_engine) as session:
            samp = session.exec(select(Sample).where(Sample.sample_name == "s20")).one()
            assert session.get(User, samp.owner_user_id).unique_id == "0000-0025"

    def test_sample_owner_and_owner_orcid_together_is_rejected(self, client, db_engine, auth_as):
        with Session(db_engine) as session:
            _user(session, "0000-0026")

        auth_as("sa-instrument-16", groups=[])
        resp = client.post("/samples", json={
            "sample_name": "s21", "owner": "0000-0026@x.com", "owner_orcid": "0000-0026",
        })
        assert resp.status_code == 422
