import threading
import time

import pytest
from sqlalchemy import text
from sqlmodel import Session

from app.tables import Dataset, Resource, ResourceACL
from tests.worlds.projects import ALICE, BOB, CONTRIBUTOR, EDITOR, OWNER, STRANGER


@pytest.fixture
def films_dataset(team_projects, db_engine):  # noqa: F811
    with Session(db_engine) as session:
        session.add_all([Resource(mfid="ds-films", resource_type="dataset"), Dataset(unique_id="ds-films", dataset_name="d", project_mfid=team_projects["films"][1]),
                         ResourceACL(mfid="ds-films", accessgroup_id=team_projects["films"][0], read=True, write=True, permission="admin")])
        session.commit()
    return "ds-films"


@pytest.mark.parametrize("caller", [OWNER, ALICE, EDITOR, CONTRIBUTOR, STRANGER])
def test_dataset_flag_matches_the_request_route(act, films_dataset, caller):  # noqa: F811
    detail = act(caller).get(f"/datasets/{films_dataset}")
    flag = detail.json()["capabilities"]["can_request_deletion"] if detail.status_code == 200 else False
    accepted = act(caller).post(f"/resources/{films_dataset}/delete", params={"reason": "x"}).status_code == 200
    assert flag == accepted
    assert accepted == (caller in (OWNER, EDITOR, CONTRIBUTOR))
    if accepted:
        pending = act(OWNER).get(f"/datasets/{films_dataset}").json()["capabilities"]
        assert pending["can_request_deletion"] is False
        assert act(OWNER).post(f"/resources/{films_dataset}/delete", params={"reason": "again"}).status_code == 409


@pytest.mark.parametrize("assigned", [False, True])
@pytest.mark.parametrize("caller", [OWNER, BOB, EDITOR, CONTRIBUTOR])
def test_project_flag_matches_the_request_route(act, team_projects, films_dataset, caller, assigned):  # noqa: F811
    slug = "films" if assigned else "bulk"
    _, mfid = team_projects[slug]
    assert act(OWNER).post(f"/projects/{slug}/users/{BOB}", params={"role": "admin"}).status_code == 200
    flag = act(caller).get(f"/projects/{slug}").json()["capabilities"]["can_request_deletion"]
    accepted = act(caller).post(f"/resources/{mfid}/delete", params={"reason": "x"}).status_code == 200
    assert flag == accepted
    assert accepted == (caller in (OWNER, BOB) and not assigned)
    if accepted:
        assert act(OWNER).get(f"/projects/{slug}").json()["capabilities"]["can_request_deletion"] is False


@pytest.mark.parametrize("caller, sees_who_and_why", [(CONTRIBUTOR, True), (OWNER, True), (EDITOR, False)])
def test_only_the_requester_and_reviewers_see_who_asked_and_why(act, films_dataset, caller, sees_who_and_why):  # noqa: F811
    assert act(CONTRIBUTOR).post(f"/resources/{films_dataset}/delete", params={"reason": "duplicate"}).status_code == 200
    request = act(caller).get(f"/datasets/{films_dataset}").json()["deletion_request"]
    assert request["status"] == "pending"
    assert (request["requester_id"], request["reason"]) == ((CONTRIBUTOR, "duplicate") if sees_who_and_why else (None, None))


def test_only_the_owner_reviews_a_project_deletion(act, team_projects):  # noqa: F811
    _, mfid = team_projects["bulk"]
    assert act(OWNER).post(f"/projects/bulk/users/{BOB}", params={"role": "admin"}).status_code == 200
    request_id = act(BOB).post(f"/resources/{mfid}/delete").json()["id"]
    for caller, may_review in ((BOB, False), (OWNER, True)):
        reviewable = act(caller).get("/deletion_requests", params={"scope": "reviewable"}).json()["items"]
        assert [r["id"] for r in reviewable] == ([request_id] if may_review else [])
        assert act(caller).get(f"/deletion_requests/{request_id}").json()["capabilities"]["can_review"] is may_review
    assert act(BOB).patch(f"/deletion_requests/{request_id}", params={"status": "approved"}).status_code == 403
    assert act(OWNER).patch(f"/deletion_requests/{request_id}", params={"status": "approved"}).status_code == 200


def test_the_requester_withdraws_a_pending_request(act, films_dataset):  # noqa: F811
    request = act(CONTRIBUTOR).post(f"/resources/{films_dataset}/delete").json()
    assert request["capabilities"]["can_withdraw"] is True
    url = f"/deletion_requests/{request['id']}"
    refused = act(OWNER).post(f"{url}/withdraw")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (403, "withdraw_not_allowed")

    withdrawn = act(CONTRIBUTOR).post(f"{url}/withdraw")
    assert withdrawn.status_code == 200, withdrawn.text
    assert (withdrawn.json()["status"], withdrawn.json()["capabilities"]) == ("withdrawn", {"can_review": False, "can_withdraw": False})
    assert films_dataset in [d["unique_id"] for d in act(OWNER).get("/datasets").json()["items"]]
    assert act(CONTRIBUTOR).post(f"{url}/withdraw").json()["detail"]["code"] == "deletion_request_closed"
    assert act(OWNER).patch(url, params={"status": "approved"}).status_code == 409
    assert act(CONTRIBUTOR).post(f"/resources/{films_dataset}/delete").status_code == 200


@pytest.mark.parametrize("method, path, params", [("post", "/withdraw", {}), ("patch", "", {"status": "rejected"})])
def test_closing_a_request_locks_the_record_before_the_request(act, films_dataset, db_engine, method, path, params):  # noqa: F811
    client = act(OWNER)
    request_id = client.post(f"/resources/{films_dataset}/delete").json()["id"]
    responses = []
    closing = threading.Thread(target=lambda: responses.append(client.request(method, f"/deletion_requests/{request_id}{path}", params=params)))
    with db_engine.connect() as deleting, db_engine.connect() as monitor:
        deleting.execute(text("SELECT 1 FROM idtype WHERE mfid = :mfid FOR UPDATE"), {"mfid": films_dataset})
        closing.start()
        waiting = text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
        deadline = time.monotonic() + 10
        while not monitor.execute(waiting).scalar() and time.monotonic() < deadline:
            monitor.rollback()
            time.sleep(0.02)
        assert monitor.execute(waiting).scalar() == 1
        deleting.execute(text("SELECT 1 FROM deletionrequest WHERE id = :id FOR UPDATE NOWAIT"), {"id": request_id})
        deleting.rollback()
        closing.join(10)
    assert [r.status_code for r in responses] == [200]
