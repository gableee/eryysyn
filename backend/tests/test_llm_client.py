import httpx
import pytest

from app.core.config import settings
from app.llm import client
from app.llm.client import LLMError, LLMUnavailable, generate


def reply(status=200, body=None):
    request = httpx.Request("POST", "http://test/api/chat")
    return httpx.Response(status, json=body if body is not None else {}, request=request)


def test_generate_sends_one_chat_request_and_returns_the_text(monkeypatch):
    seen = {}

    def fake_post(url, json, timeout):
        seen.update(url=url, json=json, timeout=timeout)
        return reply(body={"message": {"role": "assistant", "content": "  Hello [1].  "}})

    monkeypatch.setattr(client.httpx, "post", fake_post)
    assert generate("RULES", "QUESTION") == "Hello [1]."
    assert seen["url"] == f"{settings.ollama_url}/api/chat"
    assert seen["timeout"] == settings.ollama_timeout_seconds
    body = seen["json"]
    assert body["model"] == settings.ollama_model
    assert body["stream"] is False and body["think"] is False
    assert body["options"]["temperature"] == 0
    assert body["messages"] == [
        {"role": "system", "content": "RULES"},
        {"role": "user", "content": "QUESTION"},
    ]


def test_ollama_not_running_raises_llm_error(monkeypatch):
    def fake_post(url, json, timeout):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(client.httpx, "post", fake_post)
    with pytest.raises(LLMUnavailable):   # a kind of LLMError: the model cannot be reached at all
        generate("s", "u")


def test_timeout_raises_llm_error(monkeypatch):
    def fake_post(url, json, timeout):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(client.httpx, "post", fake_post)
    with pytest.raises(LLMUnavailable):   # a kind of LLMError: the model cannot be reached at all
        generate("s", "u")


def test_model_not_downloaded_raises_llm_error_with_the_reason(monkeypatch):
    monkeypatch.setattr(client.httpx, "post",
                        lambda url, json, timeout: reply(404, {"error": "model 'x' not found"}))
    with pytest.raises(LLMError, match="not found"):
        generate("s", "u")


def raw_reply(status, text):
    request = httpx.Request("POST", "http://test/api/chat")
    return httpx.Response(status, text=text, request=request)


@pytest.mark.parametrize("response", [
    raw_reply(200, "<html>proxy error</html>"),     # not JSON at all
    raw_reply(200, '["a", "list"]'),                # JSON, but not an object
    raw_reply(500, "<html>bad gateway</html>"),     # error status with a non-JSON body
    raw_reply(500, '["a", "list"]'),                # error status with a JSON list
])
def test_reply_that_is_not_a_json_object_raises_llm_error(monkeypatch, response):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, timeout: response)
    with pytest.raises(LLMError):
        generate("s", "u")


@pytest.mark.parametrize("body", [{}, {"message": {}}, {"message": {"content": "   "}}])
def test_missing_or_empty_reply_raises_llm_error(monkeypatch, body):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, timeout: reply(body=body))
    with pytest.raises(LLMError):
        generate("s", "u")


def test_llm_unavailable_is_still_an_llm_error():
    # Callers that only know LLMError (the API's 502) keep working.
    assert issubclass(LLMUnavailable, LLMError)


# --- The log never holds reply text (M5) --------------------------------------------------------
# A reply body can contain my study text or the student's question (a proxy echoing the request,
# a half-written answer). Logs go to places with weaker protection than the database, so the client
# logs only the shape of a bad reply: status, content type, length.

SECRET = "STUDY-TEXT-7f3a: the patient's chart says"


@pytest.mark.parametrize("response", [
    raw_reply(200, f"<html>{SECRET}</html>"),       # 200, not JSON
    raw_reply(200, f'["{SECRET}"]'),                # 200, JSON but not an object
    raw_reply(500, f"<html>{SECRET}</html>"),       # error status, non-JSON body
    raw_reply(502, f'["{SECRET}"]'),                # error status, JSON list
    raw_reply(500, f'{{"detail": "{SECRET}"}}'),    # error status, JSON object without "error"
])
def test_a_bad_reply_never_puts_its_text_in_the_log_or_the_error(monkeypatch, caplog, response):
    monkeypatch.setattr(client.httpx, "post", lambda url, json, timeout: response)
    with caplog.at_level("DEBUG", logger="app.llm.client"):
        with pytest.raises(LLMError) as raised:
            generate("s", "u")
    assert "STUDY-TEXT" not in caplog.text
    assert "STUDY-TEXT" not in str(raised.value)
    assert str(response.status_code) in caplog.text          # the shape is still logged
    assert f"{len(response.content)} bytes" in caplog.text


def test_ollamas_own_short_error_message_is_kept(monkeypatch, caplog):
    # {"error": "..."} is written by Ollama itself ("model not found"), not by the model: useful, keep it.
    monkeypatch.setattr(client.httpx, "post",
                        lambda url, json, timeout: reply(404, {"error": "model 'x' not found"}))
    with caplog.at_level("DEBUG", logger="app.llm.client"):
        with pytest.raises(LLMError, match="not found"):
            generate("s", "u")
    assert "model 'x' not found" in caplog.text


def test_ollamas_error_message_is_cut_short(monkeypatch, caplog):
    long_error = "model failed: " + "x" * 500
    monkeypatch.setattr(client.httpx, "post",
                        lambda url, json, timeout: reply(500, {"error": long_error}))
    with caplog.at_level("DEBUG", logger="app.llm.client"):
        with pytest.raises(LLMError) as raised:
            generate("s", "u")
    assert "x" * 201 not in caplog.text
    assert "x" * 201 not in str(raised.value)
