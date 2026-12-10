from datetime import datetime

import pytest
from sqlmodel import Session, select

from app.api.routes import deletion as deletion_routes
from app.tables import DeletionAuditLog, DeletionRequest, Resource, User
from app.models.deletion import DeletionAuditScope, DeletionRequestScope
from app.models.query_params import SortDirection
from app.auth.permissions import PlatformRole
from tests.people import person_principal

OLD = "0000-0002-1825-0097"
NEW = "0tmnyhfztdwc1000w2kspzsnh9"
GONE = "0000-0009-0000-0009"


def _audit(auth_res, **overrides):
    params = {"scope": DeletionAuditScope.ALL, "resource_id": None, "resource_type": None, "project_id": None, "project_mfid": None,
              "requester_id": None, "reviewer_id": None, "direction": SortDirection.DESC, "limit": 100, "cursor": None, "offset": 0}
    return deletion_routes.list_deletion_audit(auth_res=auth_res, **{**params, **overrides})


def _person_with_history(db_engine):
    with Session(db_engine) as session:
        user = User(unique_id=OLD, first_name="Ada", last_name="L", email=None, username="ada")
        session.add(user)
        session.flush()
        session.add(Resource(mfid="gone-dataset", resource_type="dataset"))
        request = DeletionRequest(resource_id="gone-dataset", requester_id=OLD, requester_user_id=user.id, status="rejected")
        session.add(request)
        session.add(DeletionAuditLog(resource_id="mine", resource_type="dataset", requester_id=OLD, requester_user_id=user.id,
                                     reviewer_id=OLD, reviewer_user_id=user.id, deleted_at=datetime.fromisoformat("2026-11-01T00:00:00+00:00")))
        session.add(DeletionAuditLog(resource_id="old-unlinked", resource_type="dataset", requester_id=GONE, reviewer_id=GONE,
                                     deleted_at=datetime.fromisoformat("2026-10-01T00:00:00+00:00")))
        session.commit()
        user.unique_id = NEW
        session.commit()
        return request.id


def test_my_deletion_history_survives_a_unique_id_change(db_engine):
    _person_with_history(db_engine)
    me = person_principal(user_id=NEW)
    mine = _audit(me, scope=DeletionAuditScope.SUBMITTED)
    assert [(item.resource_id, item.requester_id) for item in mine.items] == [("mine", NEW)]
    assert _audit(me, scope=DeletionAuditScope.SUBMITTED, requester_id=NEW).total == 1
    audit_id = mine.items[0].id
    assert deletion_routes.get_deletion_audit(auth_res=me, audit_id=audit_id).requester_id == NEW


def test_my_deletion_requests_survive_a_unique_id_change(db_engine):
    request_id = _person_with_history(db_engine)
    me = person_principal(user_id=NEW)
    listed = deletion_routes.list_deletion_requests(me, scope=DeletionRequestScope.SUBMITTED, status=None, limit=100, offset=0)
    assert [(item.id, item.requester_id) for item in listed.items] == [(request_id, NEW)]
    assert deletion_routes.get_deletion_request(auth_res=me, request_id=request_id).requester_id == NEW


def test_unlinked_audit_rows_show_and_filter_by_their_stored_text(db_engine):
    _person_with_history(db_engine)
    admin = person_principal(user_id="platform-admin", platform_role=PlatformRole.ADMIN)
    by_text = _audit(admin, requester_id=GONE)
    assert [(item.resource_id, item.requester_id, item.requester) for item in by_text.items] == [("old-unlinked", GONE, None)]
    assert _audit(admin, reviewer_id=GONE).total == 1
    assert _audit(admin, requester_id=OLD).total == 0
    assert _audit(admin, requester_id=NEW).total == 1


def test_a_stranger_cannot_read_an_unlinked_audit_row(db_engine):
    _person_with_history(db_engine)
    with Session(db_engine) as session:
        audit_id = session.exec(select(DeletionAuditLog.id).where(DeletionAuditLog.resource_id == "old-unlinked")).one()
    with pytest.raises(Exception) as caught:
        deletion_routes.get_deletion_audit(auth_res=person_principal(user_id="stranger"), audit_id=audit_id)
    assert caught.value.status_code == 403


def test_a_caller_without_an_internal_id_owns_no_unlinked_rows(db_engine):
    from app.auth.permissions import Principal

    _person_with_history(db_engine)
    nobody = Principal(user_id=GONE)
    assert _audit(nobody, scope=DeletionAuditScope.SUBMITTED).total == 0
    with Session(db_engine) as session:
        audit_id = session.exec(select(DeletionAuditLog.id).where(DeletionAuditLog.resource_id == "old-unlinked")).one()
    with pytest.raises(Exception) as caught:
        deletion_routes.get_deletion_audit(auth_res=nobody, audit_id=audit_id)
    assert caught.value.status_code == 403
