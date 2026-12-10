from fastapi import Response
from datetime import datetime

from sqlmodel import Session

from app.api.routes.projects import read_project
from app.auth.common import as_utc
from app.tables import Project, Resource, User
from app.models.query_params import ProjectDetailQuery
from app.auth.permissions import Principal


def test_project_response_loads_resource_by_project_mfid(db_engine):
    owner_id = "0000-0001-6402-3752"
    with Session(db_engine) as session:
        session.add(User(
            first_name="Project",
            last_name="Owner",
            email="owner@example.org",
            unique_id=owner_id,
        ))
        session.flush()
        project = Project(
            project_id="resource-identity",
            organization="LBNL",
            project_lead_orcid=owner_id,
        )
        session.add(project)
        session.commit()
        session.refresh(project)
        project_mfid = project.unique_id
        session.add(Resource(
            mfid=project_mfid,
            resource_type="project",
            creation_time=datetime.fromisoformat("2026-08-31T12:00:00+00:00"),
            modification_time=datetime.fromisoformat("2026-08-31T12:00:00+00:00"),
        ))
        session.commit()
        stored = session.get(Resource, project_mfid)
        stored.modification_time = datetime.fromisoformat("2026-08-31T13:00:00+00:00")
        session.commit()
        creation_time, modification_time = as_utc(stored.creation_time), as_utc(stored.modification_time)
        assert creation_time < modification_time

    result = read_project(
        project_ref=project_mfid,
        response=Response(),
        auth_res=Principal(user_id=owner_id),
        params=ProjectDetailQuery(),
    )

    assert (result.creation_time, result.modification_time) == (creation_time, modification_time)
    serialized = result.model_dump(mode="json")
    assert serialized["creation_time"] == creation_time.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    assert serialized["modification_time"] == modification_time.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
