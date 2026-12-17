"""Test data built through the app's own services, so a test starts from the state the app creates.

Each function takes an open session and returns the new row; the `make` fixture in conftest.py calls
them in their own committed session.
"""
from unittest.mock import patch

from app.auth.permissions import AccessGroupType, PlatformRole, Role
from app.tables import AccessGroup, Dataset, Instrument, Project, Sample, User


def person(session, username="ada", *, unique_id=None, platform_role=None, orcid=None, email=None, first_name=None, last_name="Test") -> User:
    """A person as sign-up creates one: an identity group they own and, with orcid, an ORCID login."""
    from app.services.users import provision_user

    fields = dict(first_name=first_name or username.capitalize(), last_name=last_name, email=email, username=username, platform_role=platform_role, orcid=orcid)
    if unique_id is None:
        user = provision_user(session, **fields)
    else:
        with patch("app.services.users.get_mfid_value", return_value=unique_id):
            user = provision_user(session, **fields)
    session.flush()
    return user


def service_account(session, username="robot", *, unique_id=None, platform_role=PlatformRole.CONTRIBUTOR) -> User:
    """A service account as POST /service_accounts creates one, without its key."""
    from app.services.users import sql_add_user_to_access_group
    from app.tables import get_mfid_value

    user = User(unique_id=unique_id or get_mfid_value(), username=username, first_name="", last_name="", is_service_account=True, platform_role=platform_role.value)
    session.add(user)
    session.flush()
    sql_add_user_to_access_group(user.unique_id, user.unique_id, session, role=Role.OWNER, group_type=AccessGroupType.IDENTITY)
    return user


def project(session, project_id="proj", *, owner, members=None, organization="MF", **fields) -> Project:
    """A project led and owned by owner, with members as (person, role) pairs."""
    from app.services.resources.access import sql_create_resource_acl
    from app.services.resources.rows import record_resource
    from app.services.users import sql_add_user_to_access_group

    row = Project(project_id=project_id, organization=organization, lead_user_id=owner.id, project_lead_email=owner.email, **fields)
    session.add(row)
    group = sql_add_user_to_access_group(owner.unique_id, row.unique_id, session, role=Role.OWNER, group_type=AccessGroupType.PROJECT)
    record_resource(session, row.unique_id, "project")
    sql_create_resource_acl(group, row.unique_id, read=True, write=True, session=session, permission=Role.OWNER)
    for member, role in members or ():
        sql_add_user_to_access_group(member.unique_id, row.unique_id, session, role=role, group_type=AccessGroupType.PROJECT)
    session.flush()
    return row


def instrument(session, instrument_id="scope", *, owner, location="lab", **fields) -> Instrument:
    """An instrument owned by owner, with its operator and members groups."""
    from app.services.instrument_members import create_members_group
    from app.services.resources.rows import record_resource
    from app.utils.sql_utils import add_or_update

    row = Instrument(instrument_id=instrument_id, instrument_name=instrument_id.upper(), location=location, owner=owner.unique_id, owner_user_id=owner.id, **fields)
    session.add(row)
    session.flush()
    record_resource(session, row.unique_id, "instrument")
    add_or_update(session, AccessGroup, AccessGroup.group_name == row.unique_id, group_name=row.unique_id, group_type=AccessGroupType.INSTRUMENT.value)
    create_members_group(session, row.unique_id, owner)
    session.flush()
    return row


def _record(session, row, kind, *, owner, project, instrument, public):
    from app.services.instrument_members import grant_dataset
    from app.services.resources.access import create_standard_acls, set_public, sql_create_resource_acl
    from app.services.resources.rows import record_resource
    from sqlmodel import select

    row.owner_user_id = owner.id
    row.project_mfid = project.unique_id if project is not None else None
    session.add(row)
    session.flush()
    record_resource(session, row.unique_id, kind)
    set_public(session, row.unique_id, public)
    create_standard_acls(session, row.unique_id, owner_id=owner.unique_id, requestor_id=owner.unique_id, project_mfid=row.project_mfid)
    if instrument is not None:
        operators = session.exec(select(AccessGroup).where(AccessGroup.group_name == instrument.unique_id, AccessGroup.group_type == AccessGroupType.INSTRUMENT.value)).one()
        sql_create_resource_acl(operators, row.unique_id, read=True, write=True, session=session, permission=Role.CONTRIBUTOR)
        grant_dataset(session, row.unique_id, instrument.unique_id)
    session.flush()
    return row


def dataset(session, name="ds", *, owner, project=None, instrument=None, public=False, **fields) -> Dataset:
    """A dataset as POST /datasets creates it, in project and from instrument when given."""
    row = Dataset(dataset_name=name, public=public, instrument_mfid=instrument.unique_id if instrument is not None else None, **fields)
    return _record(session, row, "dataset", owner=owner, project=project, instrument=instrument, public=public)


def sample(session, name="sample", *, owner, project=None, public=False, **fields) -> Sample:
    """A sample as POST /samples creates it, in project when given."""
    return _record(session, Sample(sample_name=name, **fields), "sample", owner=owner, project=project, instrument=None, public=public)


def group(session, name, *, members=(), group_type=None) -> AccessGroup:
    """An access group with members as (person, role) pairs."""
    from app.services.users import sql_add_user_to_access_group

    row = AccessGroup(group_name=name, group_type=group_type.value if group_type is not None else None)
    session.add(row)
    session.flush()
    for member, role in members:
        sql_add_user_to_access_group(member.unique_id, name, session, role=role)
    return row


def grant(session, mfid, to, role=Role.VIEWER):
    """Give a person (through their identity group) or a group a role on a resource."""
    from app.services.resources.access import sql_create_resource_acl
    from app.services.users import identity_group_of

    group = identity_group_of(session, to.id) if isinstance(to, User) else to
    return sql_create_resource_acl(group, mfid, read=True, write=role >= Role.CONTRIBUTOR, session=session, permission=role)
