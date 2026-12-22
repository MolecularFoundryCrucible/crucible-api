"""Project membership is the user's standing in the project's access group, keyed by the project MFID."""
from sqlmodel import Session

from app.services.resources.projects import is_project_member
from app.auth.permissions import Role


def test_real_access_group_standing_is_membership(db_engine, make):
    user = make.person("ada")
    make.project("proj_a", owner=make.person("lead"), members=[(user, Role.CONTRIBUTOR)])
    with Session(db_engine) as session:
        assert is_project_member(user.id, "proj_a", session) is True


def test_access_group_viewer_standing_is_membership(db_engine, make):
    user = make.person("ada")
    make.project("proj_c", owner=make.person("lead"), members=[(user, Role.VIEWER)])
    with Session(db_engine) as session:
        assert is_project_member(user.id, "proj_c", session) is True
