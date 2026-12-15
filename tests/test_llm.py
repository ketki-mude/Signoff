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
    for name in ("AISA_API_KEY", "AISA_MODEL", "AISA_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(llm, "_no_temperature", set())
    monkeypatch.setattr(llm, "_skipped", {})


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
    monkeypatch.delenv("AISA_API_KEY", raising=False)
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


# --- AIsa gateway first, OpenAI fallback ------------------------------------------

def test_aisa_is_used_first_when_configured(env, monkeypatch):
    monkeypatch.setenv("AISA_API_KEY", "aisa-key")
    calls = fake_post(monkeypatch, [FakeResponse(content='{"answer": "ok"}')])
    assert llm.chat_json("sys", "user", Reply).answer == "ok"
    assert calls[0]["url"] == "https://api.aisa.one/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer aisa-key"
    assert calls[0]["payload"]["model"] == llm.DEFAULT_MODEL
    assert llm.last_provider() == ("AIsa (gpt-6-luna)", "")


def test_aisa_without_balance_falls_back_to_openai_and_is_skipped_after(env, monkeypatch):
    monkeypatch.setenv("AISA_API_KEY", "aisa-key")
    calls = fake_post(monkeypatch, [
        FakeResponse(402, error="model gpt-6-luna requires a paid balance"),
        FakeResponse(content='{"answer": "from openai"}'),
        FakeResponse(content='{"answer": "again"}'),
    ])
    assert llm.chat_json("sys", "user", Reply).answer == "from openai"
    assert [c["url"].split("/")[2] for c in calls] == ["api.aisa.one", "api.openai.com"]
    provider, note = llm.last_provider()
    assert provider.startswith("OpenAI") and "AIsa" in note and "402" in note
    assert llm.chat_json("sys", "user", Reply).answer == "again"
    assert len(calls) == 3  # AIsa is not asked again in this process


def test_aisa_rate_limit_falls_back_but_aisa_is_tried_next_time(env, monkeypatch):
    monkeypatch.setenv("AISA_API_KEY", "aisa-key")
    monkeypatch.setenv("AISA_MODEL", "gpt-6-sol")
    calls = fake_post(monkeypatch, [
        FakeResponse(429, error="model_success_rate_limit_exceeded"),
        FakeResponse(content='{"answer": "fallback"}'),
        FakeResponse(content='{"answer": "aisa"}'),
    ])
    assert llm.chat_json("sys", "user", Reply).answer == "fallback"
    assert calls[0]["payload"]["model"] == "gpt-6-sol"
    assert llm.chat_json("sys", "user", Reply).answer == "aisa"
    assert calls[2]["url"].startswith("https://api.aisa.one/")


def test_aisa_alone_reports_its_error(env, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("AISA_API_KEY", "aisa-key")
    fake_post(monkeypatch, [FakeResponse(402, error="requires a paid balance")])
    with pytest.raises(SignoffError, match="AIsa: HTTP 402"):
        llm.chat_json("sys", "user", Reply)
