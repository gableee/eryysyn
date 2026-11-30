"""Settings for the whole test run. pytest imports this file before any test module."""

import os

# The app warms the claim checker up at startup (it loads RoBERTa-large). Tests must never load the
# real model, so the flag is off before app.core.config builds its settings. The startup tests turn
# it back on with monkeypatch and replace warm_up with a fake.
os.environ["CLAIM_CHECK_WARM_UP"] = "false"


import pytest  # noqa: E402  (after the env flag on purpose)


@pytest.fixture(autouse=True)
def _claim_checker_not_paused():
    """A test that makes the checker fail pauses it (see claim_check.FAILURE_PAUSE_SECONDS). Start and end every
    test unpaused, so one test's failure never turns the next test's answer into "not checked"."""
    from app.services import claim_check
    claim_check._paused_until = 0.0
    yield
    claim_check._paused_until = 0.0
