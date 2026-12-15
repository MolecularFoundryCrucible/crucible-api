"""An instrument with members of every role, a bound service account and a dataset taken on it."""
import pytest

OWNER = "0000-0002-0000-0001"
ADMIN = "0000-0002-0000-0002"
EDITOR = "0000-0002-0000-0003"
VIEWER = "0000-0002-0000-0004"
STRANGER = "0000-0002-0000-0005"
SCIENTIST = "0000-0002-0000-0006"
SA = "0sa0000000000000000000000b"


@pytest.fixture
def lab(make):
    """Everyone in the instrument lab_instrument, by unique_id."""
    named = {"olive": OWNER, "adam": ADMIN, "eddie": EDITOR, "vic": VIEWER, "stan": STRANGER, "sci": SCIENTIST}
    return {uid: make.person(name, unique_id=uid) for name, uid in named.items()} | {SA: make.service_account(unique_id=SA)}


@pytest.fixture
def lab_sign_in(act_as, lab):
    return lambda user_id: act_as(lab[user_id])


@pytest.fixture
def lab_instrument(client, make, lab, lab_sign_in):
    """OWNER's instrument with ADMIN, EDITOR and VIEWER as members and SA bound, and SCIENTIST's dataset from it."""
    mfid = make.instrument("xrd-m", owner=lab[OWNER]).unique_id
    lab_sign_in(OWNER)
    for user_id, role in ((ADMIN, "admin"), (EDITOR, "editor"), (VIEWER, "viewer")):
        assert client.post(f"/instruments/{mfid}/users/{user_id}", params={"role": role}).status_code == 200
    assert client.post(f"/instruments/{mfid}/service_accounts/{SA}").status_code == 200
    lab_sign_in(SCIENTIST)
    dataset = client.post("/datasets", json={"dataset_name": "measurement", "instrument_mfid": mfid})
    assert dataset.status_code == 200, dataset.text
    return mfid, dataset.json()["unique_id"]
