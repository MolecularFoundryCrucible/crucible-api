"""Two projects and the people around them, for join requests, membership and deletion requests."""
import pytest
from sqlmodel import Session, select

from app.auth.permissions import Role
from app.tables import AccessGroup

OWNER, EDITOR, CONTRIBUTOR = "0000-0006-0000-0001", "0000-0006-0000-0002", "0000-0006-0000-0003"
ALICE, BOB, STRANGER = "0000-0006-0000-0004", "0000-0006-0000-0005", "0000-0006-0000-0006"
NAMES = {OWNER: ("olga", "Owner"), EDITOR: ("ed", "Itor"), CONTRIBUTOR: ("cora", "Tributor"), ALICE: ("alice", "Zeta"), BOB: ("bob", "Alpha"), STRANGER: ("stan", "Ger")}


@pytest.fixture
def team(make):
    """The people of the project world, by unique_id."""
    return {orcid: make.person(name, unique_id=orcid, last_name=last_name) for orcid, (name, last_name) in NAMES.items()}


@pytest.fixture
def team_projects(make, team, db_engine):
    """Projects "films" and "bulk", owned by OWNER with EDITOR and CONTRIBUTOR as members: {slug: (group id, mfid)}."""
    groups = {}
    with Session(db_engine) as session:
        for slug, title in (("films", "Thin films"), ("bulk", "Bulk crystals")):
            project = make.project(slug, owner=team[OWNER], members=[(team[EDITOR], Role.EDITOR), (team[CONTRIBUTOR], Role.CONTRIBUTOR)], title=title)
            groups[slug] = (session.exec(select(AccessGroup.id).where(AccessGroup.group_name == project.unique_id)).one(), project.unique_id)
    return groups


@pytest.fixture
def act(client, team_projects, team, act_as):
    def _as(orcid, **kwargs):
        act_as(team[orcid], **kwargs)
        return client
    return _as
