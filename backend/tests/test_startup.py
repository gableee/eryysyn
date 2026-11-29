"""App startup: the claim checker warms up in the background, so startup is not blocked by the model load."""

import threading

from fastapi.testclient import TestClient

from app.core.config import Settings, settings
from app.main import app
from app.services import claim_check


def test_startup_warms_the_checker_up_in_a_background_thread(monkeypatch):
    release, finished = threading.Event(), threading.Event()
    seen = {}

    def slow_warm_up():                       # stands in for the real model load (seconds)
        seen["daemon"] = threading.current_thread().daemon
        release.wait(5)
        finished.set()

    # Checked on the CLASS first: if the field were missing, monkeypatch's AttributeError would print the
    # settings object. The class's field list holds names only, never values.
    assert "claim_check_warm_up" in Settings.model_fields
    monkeypatch.setattr(settings, "claim_check_warm_up", True)
    monkeypatch.setattr(claim_check, "warm_up", slow_warm_up)
    with TestClient(app) as c:                # "with" runs the startup (lifespan)
        assert not finished.is_set()          # startup returned while the warm-up still waits
        assert c.get("/docs").status_code == 200   # and the app already serves requests
        release.set()
        assert finished.wait(5)
    assert seen["daemon"] is True             # a daemon thread never keeps the server from stopping


def test_tests_never_warm_the_real_checker_up(monkeypatch):
    called = []
    monkeypatch.setattr(claim_check, "warm_up", lambda: called.append(1))
    warm_up_on = settings.claim_check_warm_up      # a local: a failing assert shows True/False, never Settings
    assert warm_up_on is False                     # set by tests/conftest.py
    with TestClient(app):
        pass
    assert called == []
