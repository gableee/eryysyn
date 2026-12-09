"""The cloud model (DeepSeek) for evaluation runs. It must never be on by accident: the app's prompts hold the
student's PDF text, and a cloud call sends that text off this machine. So only a script can switch it on."""

import logging

import httpx
import pytest

from app.core.config import settings
from app.llm import client
from app.llm.client import LLMError, LLMNoAccess, LLMUnavailable, generate

KEY = "sk-test-not-a-real-key"


def reply(status=200, body=None):
    request = httpx.Request("POST", "https://api.test/chat/completions")
    return httpx.Response(status, json=body if body is not None else {}, request=request)


def ok_body(text="Hello [1].", prompt=100, completion=20, hit=40):
    return {
        "choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion,
                  "prompt_cache_hit_tokens": hit, "prompt_cache_miss_tokens": prompt - hit},
    }


@pytest.fixture(autouse=True)
def cloud(monkeypatch):
    """Cloud on with a fake key for these tests; always put the provider and the counters back."""
    monkeypatch.setattr(settings, "deepseek_api_key", KEY)
    client.reset_cloud_usage()
    yield
    client.use_provider("ollama")
    client.reset_cloud_usage()


def test_the_provider_is_ollama_unless_a_script_switches_it():
    client.use_provider("ollama")
    assert client.provider() == "ollama"
    assert "llm_provider" not in type(settings).model_fields   # nothing in .env can turn the cloud on


def test_an_unknown_provider_is_refused():
    with pytest.raises(ValueError):
        client.use_provider("somewhere-else")


def test_cloud_request_shape_and_text(monkeypatch):
    seen = {}

    def fake_post(url, json, headers, timeout):
        seen.update(url=url, json=json, headers=headers, timeout=timeout)
        return reply(body=ok_body("  Hello [1].  "))

    monkeypatch.setattr(client.httpx, "post", fake_post)
    client.use_provider("deepseek")
    assert generate("RULES", "QUESTION") == "Hello [1]."
    assert seen["url"] == f"{settings.deepseek_url}/chat/completions"
    assert seen["headers"]["Authorization"] == f"Bearer {KEY}"
    body = seen["json"]
    assert body["model"] == settings.deepseek_model
    assert body["stream"] is False
    assert body["thinking"] == {"type": "disabled"}      # hidden reasoning off, like think=False for Ollama
    assert body["temperature"] == 0
    assert body["messages"] == [
        {"role": "system", "content": "RULES"},
        {"role": "user", "content": "QUESTION"},
    ]


def test_no_key_means_no_request(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    calls = []
    monkeypatch.setattr(client.httpx, "post", lambda *a, **k: calls.append(1))
    client.use_provider("deepseek")
    with pytest.raises(LLMError, match="DEEPSEEK_API_KEY"):
        generate("s", "u")
    assert calls == []


def test_usage_is_counted_for_the_cost_guard(monkeypatch):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, headers, timeout: reply(body=ok_body()))
    client.use_provider("deepseek")
    generate("s", "u")
    generate("s", "u")
    assert client.cloud_usage() == {"calls": 2, "prompt_tokens": 200, "completion_tokens": 40, "cache_hit_tokens": 80}


@pytest.mark.parametrize("status, word", [(401, "key"), (402, "balance"), (429, "rate"), (500, "server")])
def test_error_status_is_named_and_the_body_never_echoed(monkeypatch, status, word):
    secret_text = "STUDENT-PASSAGE-TEXT"
    monkeypatch.setattr(client.httpx, "post",
                        lambda url, json, headers, timeout: reply(status, {"error": {"message": secret_text}}))
    client.use_provider("deepseek")
    with pytest.raises(LLMError) as caught:
        generate("s", "u")
    assert str(status) in str(caught.value) and word in str(caught.value).lower()
    assert secret_text not in str(caught.value)
    assert client.cloud_usage()["calls"] == 0          # a failed call is not counted


def test_unreachable_cloud_is_llm_unavailable(monkeypatch):
    def fake_post(url, json, headers, timeout):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(client.httpx, "post", fake_post)
    client.use_provider("deepseek")
    with pytest.raises(LLMUnavailable):
        generate("s", "u")


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": [{"message": {"content": "  "}}]},
                                  {"choices": [{"message": {"content": 5}}]}])
def test_empty_or_odd_cloud_reply_is_llm_error(monkeypatch, body):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, headers, timeout: reply(body=body))
    client.use_provider("deepseek")
    with pytest.raises(LLMError):
        generate("s", "u")


def test_the_key_and_the_prompt_never_reach_the_logs(monkeypatch, caplog):
    def fake_post(url, json, headers, timeout):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(client.httpx, "post", fake_post)
    client.use_provider("deepseek")
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(LLMError):
            generate("RULES", "A-PRIVATE-QUESTION")
        monkeypatch.setattr(client.httpx, "post", lambda url, json, headers, timeout: reply(402, {}))
        with pytest.raises(LLMError):
            generate("RULES", "A-PRIVATE-QUESTION")
    text = caplog.text
    assert KEY not in text and "A-PRIVATE-QUESTION" not in text


def test_ollama_path_is_unchanged_when_the_provider_is_ollama(monkeypatch):
    client.use_provider("ollama")
    seen = {}

    def fake_post(url, json, timeout):          # no headers: the local path never carries a key
        seen["url"] = url
        return reply(body={"message": {"content": "Local."}})

    monkeypatch.setattr(client.httpx, "post", fake_post)
    assert generate("s", "u") == "Local."
    assert seen["url"] == f"{settings.ollama_url}/api/chat"


@pytest.mark.parametrize("status", [401, 402])
def test_a_refused_key_or_empty_balance_is_its_own_error_type(monkeypatch, status):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, headers, timeout: reply(status, {}))
    client.use_provider("deepseek")
    with pytest.raises(LLMNoAccess):          # retrying cannot fix it; a kind of LLMError
        generate("s", "u")


def test_other_errors_are_not_no_access(monkeypatch):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, headers, timeout: reply(429, {}))
    client.use_provider("deepseek")
    with pytest.raises(LLMError) as caught:
        generate("s", "u")
    assert not isinstance(caught.value, LLMNoAccess)
