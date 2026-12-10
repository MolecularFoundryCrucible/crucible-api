import pytest
from fastapi import HTTPException
from sqlmodel import Session, select

from app.tables import Project, User
from app.services.resources.projects import (
    resolve_project_id_to_mfid,
    resolve_project_identifiers,
    resolve_project_mfids_to_ids,
    resolve_project_mfids_to_references,
)


def _project(session, project_id, lead_orcid):
    if not session.exec(select(User).where(User.unique_id == lead_orcid)).first():
        session.add(User(first_name="L", last_name="Lead", email=f"{lead_orcid}@x", unique_id=lead_orcid))
        session.commit()
    proj = Project(project_id=project_id, organization="LBNL", project_lead_orcid=lead_orcid)
    session.add(proj)
    session.commit()
    session.refresh(proj)
    return proj


def test_resolve_project_id_to_mfid(db_engine):
    with Session(db_engine) as session:
        proj = _project(session, "proj_a", "0000-0001")
        assert resolve_project_id_to_mfid("proj_a", session) == proj.unique_id


def test_resolve_unknown_project_id_returns_none(db_engine):
    with Session(db_engine) as session:
        assert resolve_project_id_to_mfid("no-such-project", session) is None


def test_resolve_project_by_mfid(db_engine):
    with Session(db_engine) as session:
        project = _project(session, "proj_a", "0000-0001")
        assert resolve_project_identifiers(session, None, project.unique_id) == project


def test_resolve_matching_project_id_and_mfid(db_engine):
    with Session(db_engine) as session:
        project = _project(session, "proj_a", "0000-0001")
        assert resolve_project_identifiers(session, "proj_a", project.unique_id) == project


def test_resolve_conflicting_project_id_and_mfid_is_422(db_engine):
    with Session(db_engine) as session:
        project = _project(session, "proj_a", "0000-0001")
        with pytest.raises(HTTPException) as exc:
            resolve_project_identifiers(session, "proj_b", project.unique_id)
        assert exc.value.status_code == 422


def test_resolve_unknown_project_identifier_returns_none(db_engine):
    with Session(db_engine) as session:
        assert resolve_project_identifiers(session, "missing", None) is None
        assert resolve_project_identifiers(session, None, "missing") is None


def test_resolve_project_mfids_to_ids_is_batched(db_engine):
    with Session(db_engine) as session:
        p1 = _project(session, "proj_a", "0000-0001")
        p2 = _project(session, "proj_b", "0000-0002")
        result = resolve_project_mfids_to_ids([p1.unique_id, p2.unique_id, "no-such-mfid"], session)
        assert result == {p1.unique_id: "proj_a", p2.unique_id: "proj_b"}


def test_resolve_project_mfids_to_ids_empty_input(db_engine):
    with Session(db_engine) as session:
        assert resolve_project_mfids_to_ids([], session) == {}
        assert resolve_project_mfids_to_ids([None, None], session) == {}


def test_resolve_project_mfids_to_references(db_engine):
    with Session(db_engine) as session:
        project = _project(session, "proj_a", "0000-0001")
        project.title = "Project A"
        session.add(project)
        session.commit()
        references = resolve_project_mfids_to_references([project.unique_id, "missing"], session)
        assert references[project.unique_id].model_dump() == {
            "unique_id": project.unique_id,
            "project_id": "proj_a",
            "title": "Project A",
        }
