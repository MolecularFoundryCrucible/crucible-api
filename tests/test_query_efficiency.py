import pytest
from contextlib import contextmanager
from unittest.mock import MagicMock

from sqlalchemy import event
from sqlmodel import Session

import app.api.routes.join_requests as join_requests_routes
import app.api.routes.deletion as deletion_routes
import app.api.routes.files as files_routes
from app.tables import (
    AccessGroup,
    AccessGroupJoinRequest,
    AssociatedFile,
    Dataset,
    DeletionRequest,
    Project,
    Resource,
    ResourceACL,
    Sample,
    User,
)
from app.models.join_requests import JoinRequestScope, JoinRequestSort
from app.models.query_params import SortDirection
from app.auth.permissions import AccessGroupType, GroupMembership, PlatformRole, Principal, Role


@contextmanager
def _statement_count(engine):
    statements = []

    def record_statement(*args):
        statements.append(args[2])

    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)


def test_join_request_collection_uses_three_queries(db_engine):
    with Session(db_engine) as session:
        requester = User(
            first_name="Join",
            last_name="Requester",
            unique_id="join-requester",
        )
        session.add(requester)
        session.flush()
        project = Project(
            project_id="join-project",
            organization="LBNL",
            project_lead_orcid="join-requester",
        )
        session.add(project)
        session.commit()
        session.refresh(project)
        group = AccessGroup(
            group_name=project.unique_id,
            group_type=AccessGroupType.PROJECT.value,
        )
        session.add(group)
        session.commit()
        session.refresh(group)
        session.add(AccessGroupJoinRequest(
            accessgroup_id=group.id,
            requester_id=requester.unique_id,
            requester_user_id=requester.id,
        ))
        session.commit()

    principal = Principal(
        user_id="platform-admin",
        platform_role=PlatformRole.ADMIN,
    )
    with _statement_count(db_engine) as statements, Session(db_engine) as session:
        response = join_requests_routes.list_join_requests_page(
            session,
            principal,
            join_requests_routes.join_request_filters(
                scope=JoinRequestScope.ACCESSIBLE, status=None, project_mfid=None, group_name=None,
                requester_id=None, reviewer_id=None, requested_after=None, requested_before=None,
                reviewed_after=None, reviewed_before=None, q=None,
            ),
            JoinRequestSort.REQUEST_TIME, SortDirection.DESC, 100, None, 0,
        )

    assert len(statements) == 3
    assert response.items[0].group_name == "join-project"


def test_deletion_request_collection_uses_two_queries(db_engine):
    with Session(db_engine) as session:
        session.add(User(first_name="Project", last_name="Lead", unique_id="project-lead"))
        session.flush()
        dataset_project = Project(project_id="dataset-project", organization="MF", project_lead_orcid="project-lead")
        sample_project = Project(project_id="sample-project", organization="MF", project_lead_orcid="project-lead")
        session.add_all([
            dataset_project,
            sample_project,
            Dataset(
                unique_id="deletion-dataset",
                dataset_name="Dataset",
                project_mfid=dataset_project.unique_id,
            ),
            Sample(
                unique_id="deletion-sample",
                sample_name="Sample",
                project_mfid=sample_project.unique_id,
            ),
            Resource(mfid="deletion-dataset", resource_type="dataset"),
            Resource(mfid="deletion-sample", resource_type="sample"),
            DeletionRequest(
                resource_id="deletion-dataset",
                requester_id="requester",
                status="pending",
            ),
            DeletionRequest(
                resource_id="deletion-sample",
                requester_id="requester",
                status="pending",
            ),
        ])
        session.commit()

    principal = Principal(
        user_id="platform-admin",
        platform_role=PlatformRole.ADMIN,
    )
    with _statement_count(db_engine) as statements:
        response = deletion_routes.list_deletion_requests(
            principal,
            status=None,
            limit=100,
            offset=0,
        )

    assert len(statements) == 2
    assert {item.project_id for item in response.items} == {
        "dataset-project",
        "sample-project",
    }


def test_file_detail_uses_authorized_dataset_without_lazy_load(db_engine):
    with Session(db_engine) as session:
        group = AccessGroup(
            group_name="file-readers",
            group_type=AccessGroupType.CUSTOM.value,
        )
        dataset = Dataset(unique_id="file-dataset", dataset_name="Dataset")
        session.add_all([
            group,
            dataset,
            Resource(mfid="file-dataset", resource_type="dataset"),
        ])
        session.commit()
        session.refresh(group)
        session.refresh(dataset)
        session.add_all([
            ResourceACL(
                mfid="file-dataset",
                accessgroup_id=group.id,
                read=True,
                write=False,
                permission=Role.VIEWER.db_value,
            ),
            AssociatedFile(store_id="mf-storage-prod", 
                mfid="file-mfid",
                filename="file.dat",
                size=1,
                sha256_hash="hash",
                dataset_id=dataset.id,
            ),
        ])
        session.commit()
        group_id = group.id
        group_name = group.group_name

    principal = Principal(
        user_id="reader",
        groups=(GroupMembership(
            id=group_id,
            group_name=group_name,
            role=Role.VIEWER,
        ),),
    )
    with _statement_count(db_engine) as statements:
        response = files_routes.get_file(principal, "file-mfid", MagicMock())

    assert len(statements) == 1
    assert response.dataset_mfid == "file-dataset"


def _grants_world(db_engine, people, projects):
    from app.tables import ResourceACL, Resource, User
    with Session(db_engine) as session:
        session.add(Resource(mfid="shared-ds", resource_type="dataset"))
        session.add(Dataset(unique_id="shared-ds", dataset_name="shared"))
        for n in range(people):
            orcid = f"0000-0010-0000-{n:04d}"
            session.add(User(first_name="P", last_name=str(n), email=None, unique_id=orcid))
            group = AccessGroup(group_name=orcid, group_type=AccessGroupType.IDENTITY.value)
            session.add(group)
            session.flush()
            session.add(ResourceACL(mfid="shared-ds", accessgroup_id=group.id, read=True, write=False, permission="viewer"))
        for n in range(projects):
            project = Project(project_id=f"grant-proj-{n}", organization="MF", project_lead_orcid="0000-0010-0000-0000")
            session.add(project)
            session.flush()
            group = AccessGroup(group_name=project.unique_id, group_type=AccessGroupType.PROJECT.value)
            session.add(group)
            session.flush()
            session.add(ResourceACL(mfid="shared-ds", accessgroup_id=group.id, read=True, write=False, permission="viewer"))
        session.commit()


@pytest.mark.parametrize("people, projects", [(2, 1), (12, 6)])
def test_grant_principals_resolve_in_constant_queries(db_engine, people, projects):
    from sqlmodel import select

    from app.services.resources.access import access_grant_reads
    from app.tables import ResourceACL
    _grants_world(db_engine, people, projects)
    with Session(db_engine) as session:
        rows = [(ag, acl.permission) for acl, ag in session.exec(
            select(ResourceACL, AccessGroup).join(AccessGroup, AccessGroup.id == ResourceACL.accessgroup_id)
            .where(ResourceACL.mfid == "shared-ds")).all()]
        with _statement_count(db_engine) as statements:
            grants = access_grant_reads(session, rows)
    assert len(grants) == people + projects
    assert {grant.principal_type for grant in grants} == {"user", "project"}
    assert len(statements) <= 3


@pytest.mark.parametrize("members", [2, 12])
def test_instrument_members_load_in_constant_queries(db_engine, members):
    from app.services.instrument_members import load_members
    from app.tables import Instrument, Resource, User
    from app.auth.permissions import Principal, Role
    from tests.instrument_members_seed import seed_instrument_members
    with Session(db_engine) as session:
        session.add_all([Instrument(unique_id="inst-many", instrument_id="many", instrument_name="Many", location="b30"),
                         Resource(mfid="inst-many", resource_type="instrument")])
        people = {}
        for n in range(members):
            orcid = f"0000-0011-0000-{n:04d}"
            session.add(User(first_name="P", last_name=str(n), email=None, unique_id=orcid))
            people[orcid] = Role.OWNER if n == 0 else Role.VIEWER
        session.flush()
        seed_instrument_members(session, "inst-many", people)
        session.commit()
        with _statement_count(db_engine) as statements:
            grants = load_members(session, Principal(user_id="0000-0011-0000-0000"), "inst-many")
    assert len(grants) == members
    assert len(statements) <= 3


def test_adding_a_file_does_not_load_the_datasets_other_files(client, db_engine, auth_as):
    from app.tables import AssociatedFile, Dataset, Resource
    from app.auth.permissions import PlatformRole
    with Session(db_engine) as session:
        dataset = Dataset(unique_id="ds-many", dataset_name="d")
        session.add_all([dataset, Resource(mfid="ds-many", resource_type="dataset")])
        session.flush()
        session.add_all([AssociatedFile(store_id="mf-storage-prod", dataset_id=dataset.id, filename=f"f{i}", size=1, sha256_hash=str(i)) for i in range(3)])
        session.commit()
    auth_as("admin", platform_role=PlatformRole.ADMIN)
    with _statement_count(db_engine) as statements:
        response = client.post("/datasets/ds-many/files", json={"filename": "new.h5", "size": 1, "sha256_hash": "n", "storage_backend": "globus"})
    assert response.status_code == 200, response.text
    file_reads = [s for s in statements if s.lstrip().upper().startswith("SELECT") and "FROM associatedfile" in s]
    collection_loads = [s for s in file_reads if "dataset_id" in s.split("WHERE", 1)[-1] and "filename" not in s.split("WHERE", 1)[-1]]
    assert collection_loads == []
