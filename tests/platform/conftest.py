from datetime import timedelta

import pytest

from app.services.workers import live


@pytest.fixture
def clock(monkeypatch):
    start = live.now()
    offset = {"value": timedelta()}
    monkeypatch.setattr(live, "now", lambda: start + offset["value"])
    return offset
