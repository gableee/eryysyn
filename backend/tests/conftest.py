"""Settings for the whole test run. pytest imports this file before any test module."""

import os

# The app warms the claim checker up at startup (it loads RoBERTa-large). Tests must never load the
# real model, so the flag is off before app.core.config builds its settings. The startup tests turn
# it back on with monkeypatch and replace warm_up with a fake.
os.environ["CLAIM_CHECK_WARM_UP"] = "false"
