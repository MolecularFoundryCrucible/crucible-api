"""POST /resources/{mfid}/transfer_ownership.

Two resource shapes, covered separately: a project (one ACL entry, ever;
ownership is standing within its own group) and a dataset (ownership is an
ACL row on the owner's personal ORCID group). Both demote the previous owner
to admin rather than removing them, and both default to a no-op preview
unless ?confirm=true.
"""
from sqlmodel import Session, select

from app.tables import AccessGroup, Dataset, Project, ResourceACL, User, UserAccessGroupLink
from app.auth.permissions import Role


class TestProjectTransfer:
    def _setup(self, make, members=()):
        old_owner = make.person("oldlead", unique_id="0000-0001")
        new_owner = make.person("newlead", unique_id="0000-0002")
        return old_owner, new_owner, make.project("proj_x", owner=old_owner, members=members)

    def _links(self, session, project):
        group = session.exec(select(AccessGroup.id).where(AccessGroup.group_name == project.unique_id)).one()
        return session.exec(select(UserAccessGroupLink).where(UserAccessGroupLink.accessgroup_id == group)).all()

    def test_preview_does_not_mutate_anything(self, client, db_engine, make, act_as):
        old_owner, _, proj = self._setup(make)
        mfid = proj.unique_id
        act_as(old_owner)

        resp = client.post(f"/resources/{mfid}/transfer_ownership", json={"new_owner": "newlead"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["resource_id"] == mfid
        assert body["resource_mfid"] == mfid
        assert body["previous_owner"]["unique_id"] == "0000-0001"
        assert body["new_owner"]["unique_id"] == "0000-0002"

        with Session(db_engine) as session:
            [link] = self._links(session, proj)
            assert link.role == "owner"
            proj = session.exec(select(Project).where(Project.project_id == "proj_x")).one()
            assert proj.lead_user_id == link.user_id

    def test_confirm_transfers_standing_and_syncs_lead_pointer(self, client, db_engine, make, act_as):
        old_owner, new_owner, proj = self._setup(make)
        act_as(old_owner)

        resp = client.post(f"/resources/{proj.unique_id}/transfer_ownership?confirm=true",
                           json={"new_owner": "newlead"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            links = {l.user_id: l.role for l in self._links(session, proj)}
            assert links[old_owner.id] == "admin"     # demoted, not removed
            assert links[new_owner.id] == "owner"

            proj = session.exec(select(Project).where(Project.project_id == "proj_x")).one()
            assert proj.lead_user_id == new_owner.id

    def test_naming_the_new_owner_by_email_still_works_but_is_deprecated(self, client, db_engine, make, act_as):
        old_owner, new_owner, proj = self._setup(make)
        with Session(db_engine) as session:
            session.get(User, new_owner.id).email = "newlead@example.com"
            session.commit()
        act_as(old_owner)
        by_email = client.post(f"/resources/{proj.unique_id}/transfer_ownership", json={"new_owner_ref": "newlead@example.com"})
        assert by_email.status_code == 200 and by_email.json()["new_owner"]["unique_id"] == "0000-0002"
        assert by_email.headers["Deprecation"] == "@1797552000"
        by_username = client.post(f"/resources/{proj.unique_id}/transfer_ownership", json={"new_owner_ref": "newlead"})
        assert by_username.status_code == 200 and "Deprecation" not in by_username.headers

    def test_non_owner_cannot_transfer(self, client, make, act_as):
        admin = make.person("padmin")
        _, _, proj = self._setup(make, members=[(admin, Role.ADMIN)])
        act_as(admin)

        resp = client.post(f"/resources/{proj.unique_id}/transfer_ownership?confirm=true",
                           json={"new_owner": "newlead"})
        assert resp.status_code == 403


def _grants(session, mfid):
    return dict(session.exec(select(AccessGroup.group_name, ResourceACL.permission).join(
        AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id).where(ResourceACL.mfid == mfid)).all())


class TestDatasetTransfer:
    def test_confirm_moves_the_acl_row_and_syncs_owner_columns(self, client, db_engine, make, act_as):
        """The old owner's personal-group grant is removed outright, not
        demoted -- unlike a project, leaving "Alice's personal group is admin
        here" behind doesn't fit what a personal group means."""
        old_owner = make.person("oldowner", unique_id="0000-0011")
        make.person("newowner", unique_id="0000-0012")
        make.dataset("d", owner=old_owner, unique_id="ds_1")
        act_as(old_owner)

        resp = client.post("/resources/ds_1/transfer_ownership?confirm=true",
                           json={"new_owner": "newowner"})
        assert resp.status_code == 200, resp.text

        with Session(db_engine) as session:
            acls = _grants(session, "ds_1")
            assert "0000-0011" not in acls
            assert acls["0000-0012"] == "owner"

            ds = session.exec(select(Dataset).where(Dataset.unique_id == "ds_1")).one()
            assert session.get(User, ds.owner_user_id).unique_id == "0000-0012"

    def test_new_owner_without_a_personal_group_is_rejected(self, client, db_engine, make, act_as):
        """resolve_user_by_identifier finds the user, but they have no
        AccessGroup -- a state that shouldn't exist for a real registered
        user, but must fail loudly rather than silently grant nothing."""
        old_owner = make.person("oldowner")
        make.dataset("d", owner=old_owner, unique_id="ds_2")
        with Session(db_engine) as session:
            session.add(User(first_name="T", last_name="0022", email="0000-0022@x.com", unique_id="0000-0022"))
            session.commit()

        act_as(old_owner)
        resp = client.post("/resources/ds_2/transfer_ownership?confirm=true",
                           json={"new_owner": "0000-0022@x.com"})
        assert resp.status_code == 409
