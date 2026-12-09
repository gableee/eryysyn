"""The ONLY file that knows which LLM we use and how to talk to it.

Everything else calls generate(system, user) and gets text back. To switch provider
(Ollama -> a paid API), rewrite the inside of generate(). Nothing else changes.
Tests replace generate() with a fake, so they never wait for a real model.
"""

import logging

import httpx

from app.core.config import settings

log = logging.getLogger(__name__)


class LLMError(Exception):
    """The model could not give us an answer (not running, not downloaded, too slow, empty reply)."""


class LLMUnavailable(LLMError):
    """The model could not be reached at all (connection refused, timeout). A second call right away
    would fail the same way, so callers should not retry it within the same request."""


_PROVIDERS = ("ollama", "deepseek")
_provider = "ollama"
_warned_cloud = False
_usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0}


def provider() -> str:
    return _provider


def use_provider(name: str) -> None:
    """Pick who writes answers: 'ollama' (the default, local) or 'deepseek' (cloud). Only the evaluation scripts call
    this. The app never does, so a student's PDF text cannot reach the cloud by a setting left in .env."""
    global _provider
    if name not in _PROVIDERS:
        raise ValueError(f"Unknown provider {name!r}")
    _provider = name


def cloud_usage() -> dict:
    """Tokens used by successful cloud calls so far (for the cost guard of an evaluation run)."""
    return dict(_usage)


def reset_cloud_usage() -> None:
    for key in _usage:
        _usage[key] = 0


class LLMNoAccess(LLMError):
    """The cloud refused the key (401) or the account has no balance (402). Retrying cannot fix it."""


def generate(system: str, user: str) -> str:
    """Send one question to the model and return its reply text.

    system = our rules (and the user's tone instructions).  user = passages + question.
    Raises LLMError on any failure, so callers handle ONE error type, not httpx details.
    """
    if _provider == "deepseek":
        return _generate_cloud(system, user)
    return _generate_ollama(system, user)


_CLOUD_ERRORS = {401: "the API key was refused", 402: "the account has no balance left",
                 429: "rate limit reached, sending too fast", 500: "server error at the provider", 503: "the server is overloaded"}


def _generate_cloud(system: str, user: str) -> str:
    """The same contract as the Ollama path, to DeepSeek's OpenAI-style endpoint. The prompt leaves this machine.
    Logs and errors hold only the status code and sizes: never the key, the prompt or the reply."""
    global _warned_cloud
    if not settings.deepseek_api_key:
        raise LLMError("DEEPSEEK_API_KEY is not set (put it in backend/.env)")
    if not _warned_cloud:
        _warned_cloud = True
        log.warning("Cloud model in use: prompts are sent to %s", settings.deepseek_url)
    body = {
        "model": settings.deepseek_model,
        "stream": False,
        "thinking": {"type": "disabled"},   # no hidden reasoning: slower, costs tokens, and can leak into the text
        "temperature": 0,                   # the docs do not say whether it is honoured with thinking off: unconfirmed
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    try:
        response = httpx.post(
            f"{settings.deepseek_url}/chat/completions",
            json=body,
            headers={"Authorization": f"Bearer {settings.deepseek_api_key}"},
            timeout=settings.deepseek_timeout_seconds,
        )
    except httpx.HTTPError as exc:
        log.error("Cloud LLM request failed (%s)", type(exc).__name__)      # the type only
        raise LLMUnavailable(f"Could not reach the cloud model ({type(exc).__name__})") from None
    if response.status_code != 200:
        reason = _CLOUD_ERRORS.get(response.status_code, "unexpected error")
        log.error("Cloud LLM returned %s (%s)", response.status_code, _shape(response))
        error = LLMNoAccess if response.status_code in (401, 402) else LLMError
        raise error(f"Cloud model error {response.status_code}: {reason}")

    data = _json_object(response)
    choices = data.get("choices") if data is not None else None
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        log.error("Cloud LLM reply had no text (%s)", _shape(response))
        raise LLMError("The cloud model returned an empty or unexpected reply")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    _usage["calls"] += 1
    _usage["prompt_tokens"] += _count(usage.get("prompt_tokens"))
    _usage["completion_tokens"] += _count(usage.get("completion_tokens"))
    _usage["cache_hit_tokens"] += _count(usage.get("prompt_cache_hit_tokens"))
    return content.strip()


def _count(value) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def _generate_ollama(system: str, user: str) -> str:
    body = {
        "model": settings.ollama_model,
        "stream": False,                 # wait for the whole answer instead of word-by-word pieces
        "think": False,                  # no hidden reasoning step: it adds delay and can leak into the text
        "options": {"temperature": 0},   # always pick the most likely next word: same question, same answer
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }

    try:
        response = httpx.post(
            f"{settings.ollama_url}/api/chat",
            json=body,
            timeout=settings.ollama_timeout_seconds,
        )
    except httpx.HTTPError as exc:       # connection refused, timeout, DNS, ...
        log.exception("LLM request failed")
        raise LLMUnavailable(f"Could not reach the model: {exc}") from exc

    if response.status_code != 200:      # e.g. 404 when the model is not downloaded
        reason = _error_reason(response)
        log.error("LLM returned %s (%s): %s", response.status_code, _shape(response), reason)
        raise LLMError(f"Model error {response.status_code}: {reason}")

    # A proxy error page (HTML) or a JSON list would otherwise raise ValueError / AttributeError,
    # which are not LLMError, and the endpoint would answer 500 instead of 502.
    data = _json_object(response)
    if data is None:
        log.error("LLM returned %s, not a JSON object (%s)", response.status_code, _shape(response))
        raise LLMError("The model returned an unexpected reply")

    # .get(...) instead of [...] so a reply with a missing key becomes LLMError, not KeyError.
    message = data.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    content = content if isinstance(content, str) else ""
    if not content.strip():
        log.error("LLM returned an empty reply")
        raise LLMError("The model returned an empty reply")
    return content.strip()


def _json_object(response: httpx.Response) -> dict | None:
    """The body as a dict, or None if it is not JSON or not a JSON object."""
    try:
        data = response.json()
    except ValueError:            # json.JSONDecodeError is a subclass of ValueError
        return None
    return data if isinstance(data, dict) else None


def _error_reason(response: httpx.Response) -> str:
    """Ollama explains failures as {"error": "..."}: written by Ollama itself ("model 'x' not found"),
    not by the model, so it is safe and useful to keep (cut to 200 characters). Anything else is
    NEVER echoed: a reply body can hold my study text or the student's question (a proxy echoing the
    request, a half-written answer), and logs are less protected than the database."""
    data = _json_object(response)
    if data is not None and isinstance(data.get("error"), str):
        return data["error"][:200]
    return "no error message from Ollama"


def _shape(response: httpx.Response) -> str:
    """What a bad reply looked like, without its text: content type and size."""
    content_type = response.headers.get("content-type", "no content type")
    return f"{content_type}, {len(response.content)} bytes"
