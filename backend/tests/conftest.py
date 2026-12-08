"""Settings for the whole test run. pytest imports this file before any test module."""

import os
import sys

# The app warms the claim checker up at startup (it loads RoBERTa-large). Tests must never load the
# real model, so the flag is off before app.core.config builds its settings. The startup tests turn
# it back on with monkeypatch and replace warm_up with a fake.
os.environ["CLAIM_CHECK_WARM_UP"] = "false"
os.environ["INJECTION_JUDGE"] = "false"


import pytest  # noqa: E402  (after the env flag on purpose)


@pytest.fixture(autouse=True)
def _claim_checker_not_paused():
    """A test that makes the checker fail pauses it (see claim_check.FAILURE_PAUSE_SECONDS). Start and end every
    test unpaused, so one test's failure never turns the next test's answer into "not checked"."""
    from app.services import claim_check
    claim_check._paused_until = 0.0
    yield
    claim_check._paused_until = 0.0


@pytest.fixture(scope="session", autouse=True)
def _uploads_never_load_the_injection_classifier():
    """Every upload scans its chunks for injected instructions (rules + the DeBERTa classifier). Tests never
    load that model: for the whole run the shipped threshold is None, so uploads run the rules only. Tests
    that need a classifier flag fake injection.scan / classifier_scores themselves.
    Session scope, so it also covers module-scoped fixtures that upload. Test modules are all imported
    before any fixture runs: if none imported the detector, no upload can happen and torch need not load."""
    module = sys.modules.get("app.rag.injection")
    if module is None:
        yield
        return
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(module, "INJECTION_THRESHOLD", None)
        yield
