"""Settings must never show a secret when printed. Built from FAKE values only: never the real .env."""

from app.core.config import Settings

FAKE_PASSWORD = "FAKE_PW_123"
FAKE_KEY = "FAKE_KEY_456"


def test_settings_repr_never_shows_secrets():
    fake = Settings(
        database_url=f"postgresql://user:{FAKE_PASSWORD}@host/db",
        supabase_url="https://example.supabase.co",
        supabase_secret_key=FAKE_KEY,
        _env_file=None,                       # the explicit fakes above win over any environment value
    )
    for text in (repr(fake), str(fake)):
        assert FAKE_PASSWORD not in text and FAKE_KEY not in text
    assert "https://example.supabase.co" in repr(fake)   # the rest is still shown (it is not hidden by accident)
