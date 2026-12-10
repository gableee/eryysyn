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

    # A cloud model (DeepSeek) for EVALUATION RUNS only. There is deliberately no setting that picks the provider:
    # the app always uses Ollama, and only a script can switch to the cloud (app/llm/client.py use_provider), because a
    # cloud call sends the prompt, which holds the student's PDF text, off this machine. Put the key in .env as
    # DEEPSEEK_API_KEY. Model id from the provider's pricing page ("deepseek-flash" = DeepSeek-V4.1-Flash).
    deepseek_api_key: str = Field("", repr=False)
    deepseek_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_timeout_seconds: float = 120

    # Load the claim checker at startup, in a background thread, so the first answer does not wait for it.
    # CLAIM_CHECK_WARM_UP=false turns it off (the tests do, in tests/conftest.py: they never load the real model).
    claim_check_warm_up: bool = True

    # Split a question about several things into one search per thing (app/rag/split.py). One extra model call per
    # question. OFF until it passes its test (docs/superpowers/specs/2026-12-10-query-split-design.md).
    # QUERY_SPLIT=true turns it on.
    query_split: bool = False

    # Add a textbook-word rewrite as a second search query (app/rag/expand.py).
    # QUERY_EXPAND=true turns it on after it passes its fresh held-out test.
    query_expand: bool = False

    # Answer supported clauses and disclose unsupported clauses in a multi-part question. OFF until the Phase 4
    # half-answered evaluation passes. HALF_ANSWER_RULE=true turns it on.
    half_answer_rule: bool = False

    # Ask the local judge model whether a PDF passage holds a hidden instruction for an AI (app/rag/judge.py).
    # OFF by default: it did not pass the sealed test (docs/experiments/2026-12-04-injection-judge.md).
    # INJECTION_JUDGE=true turns it on.
    injection_judge: bool = False

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()
