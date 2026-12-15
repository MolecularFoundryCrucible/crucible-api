"""Project membership is the user's standing in the project's access group, keyed by the project MFID."""
from sqlmodel import Session

from app.services.resources.projects import is_project_group, is_project_member, sql_get_projects_for_user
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


def test_sql_get_projects_for_user_matches_is_project_member(db_engine, make):
    user = make.person("ada")
    make.project("proj_d", owner=user)
    with Session(db_engine) as session:
        projects = sql_get_projects_for_user(user.unique_id, session)
        assert [p.project_id for p in projects] == ["proj_d"]


def test_is_project_group_distinguishes_projects_from_other_groups(db_engine, make):
    user = make.person("ada")
    proj = make.project("real_proj", owner=user)
    with Session(db_engine) as session:
        assert is_project_group(proj.unique_id, session) is True
        assert is_project_group(user.unique_id, session) is False  # an identity group
        assert is_project_group("some-instrument", session) is False
