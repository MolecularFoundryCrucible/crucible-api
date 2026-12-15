"""Project members and their roles come from the project's access group."""
import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.tables import AccessGroup, UserAccessGroupLink
from app.api.routes.projects import _get_project_users
from app.auth.permissions import Principal, Role


def test_member_role_comes_from_the_project_access_group(db_engine, make):
    lead, member = make.person("lead"), make.person("member")
    proj = make.project("proj_x", owner=lead, members=[(member, Role.CONTRIBUTOR)], organization="LBNL")
    with Session(db_engine) as session:
        result = {u.unique_id: u.role for u in _get_project_users(proj, session, Principal(user_id=lead.unique_id))}
        assert result == {lead.unique_id: "owner", member.unique_id: "contributor"}


def test_access_group_link_with_null_role_is_rejected(db_engine, make):
    user = make.person("unbackfilled")
    proj = make.project("proj_y", owner=make.person("lead"), organization="LBNL")
    with Session(db_engine) as session:
        group = session.exec(select(AccessGroup).where(AccessGroup.group_name == proj.unique_id)).one()
        session.add(UserAccessGroupLink(user_id=user.id, accessgroup_id=group.id, role=None))
        with pytest.raises(IntegrityError):
            session.commit()
