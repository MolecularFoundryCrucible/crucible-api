"""Access that datasets and samples get from the project they belong to. This module says which records
inherit, from where and how much; app.auth.authorization combines that with a record's own grants."""
from sqlalchemy import and_, cast, false, inspect, literal, or_
from sqlmodel import select

from app.auth.permissions import AccessGroupType, Role
from app.tables import RESOURCE_ROLE, AccessGroup, Dataset, Instrument, Project, Sample

INHERITING_MODELS = (Dataset, Sample)
INHERITED_ROLE = Role.ADMIN
"""The most a project member gets on the project's records: their project role, up to this one."""


def inherited_grants(mfids) -> list:
    """Selects of (mfid, accessgroup_id, permission) that give each record's project its access, in the
    form of the record's own grants."""
    return [
        select(model.unique_id, AccessGroup.id, cast(literal(INHERITED_ROLE.db_value), RESOURCE_ROLE))
        .join(AccessGroup, and_(AccessGroup.group_name == model.project_mfid, AccessGroup.group_type == AccessGroupType.PROJECT.value))
        .where(model.unique_id.in_(mfids))
        for model in INHERITING_MODELS
    ]


def belongs_to_project(resource_model, resource_id_column, project_mfids):
    """SQL filter for records that belong to one of the projects. `resource_model` may hold the records or
    only refer to them through `resource_id_column`, as metadata does."""
    table = inspect(resource_model).mapper.class_
    if not project_mfids or table in (AccessGroup, Instrument, Project):
        return false()
    if table in INHERITING_MODELS:
        return resource_model.project_mfid.in_(project_mfids)
    return or_(*(
        resource_id_column.in_(select(model.unique_id).where(model.project_mfid.in_(project_mfids)).correlate(None))
        for model in INHERITING_MODELS
    ))
