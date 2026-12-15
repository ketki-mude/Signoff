import json

import pytest
from pydantic import BaseModel

from signoff import llm
from signoff.models import SignoffError


class Reply(BaseModel):
    answer: str


class FakeResponse:
    def __init__(self, status=200, content=None, error=None):
        self.status_code = status
        self._body = ({"choices": [{"message": {"content": content}}]} if content is not None
                      else {"error": {"message": error or ""}})

    def json(self):
        return self._body


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(llm, "setup_env", lambda: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setattr(llm, "_temperature_supported", True)


def fake_post(monkeypatch, responses):
    calls = []

    def _post(url, headers, payload):
        calls.append({"url": url, "headers": headers, "payload": json.loads(json.dumps(payload))})
        return responses.pop(0)

    monkeypatch.setattr(llm, "_post", _post)
    return calls


def test_valid_json_first_try(env, monkeypatch):
    calls = fake_post(monkeypatch, [FakeResponse(content='{"answer": "ok"}')])
    assert llm.chat_json("sys", "user", Reply).answer == "ok"
    payload = calls[0]["payload"]
    assert calls[0]["url"] == "https://api.openai.com/v1/chat/completions"
    assert payload["temperature"] == 0 and payload["model"] == llm.DEFAULT_MODEL
    assert payload["response_format"] == {"type": "json_object"}


def test_one_retry_on_invalid_json(env, monkeypatch):
    calls = fake_post(monkeypatch, [FakeResponse(content="not json"),
                                    FakeResponse(content='{"answer": "fixed"}')])
    assert llm.chat_json("sys", "user", Reply).answer == "fixed"
    assert len(calls) == 2
    assert "not valid" in calls[1]["payload"]["messages"][-1]["content"]


def test_gives_up_after_one_retry(env, monkeypatch):
    calls = fake_post(monkeypatch, [FakeResponse(content='{"wrong": 1}'),
                                    FakeResponse(content='{"wrong": 2}')])
    with pytest.raises(SignoffError, match="valid JSON"):
        llm.chat_json("sys", "user", Reply)
    assert len(calls) == 2


def test_drops_temperature_when_model_rejects_it(env, monkeypatch):
    calls = fake_post(monkeypatch, [
        FakeResponse(400, error="Unsupported value: 'temperature' does not support 0"),
        FakeResponse(content='{"answer": "ok"}'),
    ])
    assert llm.chat_json("sys", "user", Reply).answer == "ok"
    assert "temperature" not in calls[1]["payload"]


def test_http_error_is_readable_and_hides_key(env, monkeypatch):
    fake_post(monkeypatch, [FakeResponse(401, error="Incorrect API key provided")])
    with pytest.raises(SignoffError) as exc:
        llm.chat_json("sys", "user", Reply)
    assert "HTTP 401" in str(exc.value) and "test-key" not in str(exc.value)


def test_missing_key(monkeypatch):
    monkeypatch.setattr(llm, "setup_env", lambda: None)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    with pytest.raises(SignoffError, match="LLM_API_KEY"):
        llm.chat_json("sys", "user", Reply)


def test_rejects_plain_http_base_url(env, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway.example.com/v1")
    with pytest.raises(SignoffError, match="https"):
        llm.chat_json("sys", "user", Reply)


def test_strips_litellm_provider_prefix(env, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "openai/gpt-test")
    calls = fake_post(monkeypatch, [FakeResponse(content='{"answer": "ok"}')])
    llm.chat_json("sys", "user", Reply)
    assert calls[0]["payload"]["model"] == "gpt-test"
