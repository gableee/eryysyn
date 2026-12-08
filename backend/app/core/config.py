from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    # repr=False: these two hold secrets (the DB password is inside the URL). Without it, repr(settings) prints
    # them, and so does any pytest assertion or monkeypatch error that mentions the settings object.
    database_url: str = Field(repr=False)
    supabase_url: str
    supabase_secret_key: str = Field(repr=False)

    # The LLM that writes answers. Defaults mean .env needs no change; override with OLLAMA_MODEL=... to compare models.
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "bonsai-2:4b"
    ollama_timeout_seconds: float = 180  # the first call loads the model into memory (~45 s here)

    # Load the claim checker at startup, in a background thread, so the first answer does not wait for it.
    # CLAIM_CHECK_WARM_UP=false turns it off (the tests do, in tests/conftest.py: they never load the real model).
    claim_check_warm_up: bool = True

    # Ask the local judge model whether a PDF passage holds a hidden instruction for an AI (app/rag/judge.py).
    # OFF by default: it did not pass the sealed test (docs/experiments/2026-12-04-injection-judge.md).
    # INJECTION_JUDGE=true turns it on.
    injection_judge: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()