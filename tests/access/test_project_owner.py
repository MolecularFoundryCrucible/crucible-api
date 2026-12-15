"""is_project_owner is the real "project lead" check now — Project.
project_lead_orcid is a denormalized display pointer, not read for
authorization (see docs/permissions.md, "The project
lead"). The one subtlety: it must confirm proj_id is an actual project before
checking standing, since owner standing in a caller's own ORCID group is
trivially true for everyone and would otherwise let `?group_name=<my orcid>`
impersonate project-lead authorization in access_groups.py's join-request
routes.

The access group is keyed by the project's MFID (Project.unique_id), not its
project_id — see docs/permissions.md, "Groups".
"""
from sqlmodel import Session

from app.auth.permissions import Role
from app.services.resources.projects import is_project_owner


def test_owner_standing_in_the_project_group_is_the_lead(db_engine, make):
    lead = make.person("lead")
    make.project("proj_a", owner=lead)
    with Session(db_engine) as session:
        assert is_project_owner(lead.id, "proj_a", session) is True


def test_admin_standing_is_not_ownership(db_engine, make):
    admin = make.person("admin")
    make.project("proj_b", owner=make.person("lead"), members=[(admin, Role.ADMIN)])
    with Session(db_engine) as session:
        assert is_project_owner(admin.id, "proj_b", session) is False


def test_owner_of_your_own_orcid_group_does_not_make_you_the_lead_of_an_unrelated_name(db_engine, make):
    """The exact bug this closes: everyone is owner in their own ORCID group,
    so a naive standing check on an arbitrary group_name would trivially
    pass whenever group_name happens to equal the caller's own ORCID."""
    user = make.person("ada")
    with Session(db_engine) as session:
        assert is_project_owner(user.id, user.unique_id, session) is False


def test_no_standing_at_all_is_not_ownership(db_engine, make):
    make.project("proj_c", owner=make.person("lead"))
    with Session(db_engine) as session:
        assert is_project_owner(-1, "proj_c", session) is False
