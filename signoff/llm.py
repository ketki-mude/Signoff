"""OpenAI-compatible chat client for Signoff's own LLM calls (extract, verdicts, answers).

Providers, in order:
- AIsa gateway when AISA_API_KEY is set (AISA_MODEL, AISA_BASE_URL optional).
- OpenAI (or LLM_BASE_URL) with LLM_API_KEY: the fallback when AIsa refuses (no balance, rate limit,
  outage), and the only provider when AIsa is not configured.
Cognee keeps using LLM_API_KEY directly; its stored embeddings come from OpenAI.
Replies must be JSON matching a pydantic model; one retry on invalid JSON.
"""

from __future__ import annotations

import json
import os
from urllib.parse import urlparse

import requests
from pydantic import BaseModel, ValidationError

from signoff.config import setup_env
from signoff.models import SignoffError

DEFAULT_BASE_URL = "https://api.openai.com/v1"
AISA_BASE_URL = "https://api.aisa.one/v1"
DEFAULT_MODEL = "gpt-6-luna"  # same default model Cognee uses, so one key covers both
TIMEOUT = (10, 120)  # connect, read (seconds)
FALLBACK_STATUS = {401, 402, 403, 404, 408, 429, 500, 502, 503, 504}  # AIsa refused: try the next provider

# Some models only accept their default temperature; remember that per provider once seen.
_no_temperature: set[str] = set()
# Providers that refused for good in this process (e.g. AIsa without balance), with the reason.
_skipped: dict[str, str] = {}
_last = {"provider": "", "note": ""}


def _https(base: str, name: str) -> str:
    parsed = urlparse(base)
    local = parsed.hostname in ("localhost", "127.0.0.1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise SignoffError(f"{name} must be an https:// URL.")
    return base.rstrip("/")


def _model(value: str | None) -> str:
    model = value or DEFAULT_MODEL
    return model.split("/", 1)[1] if model.startswith("openai/") else model  # Cognee/LiteLLM style


def _providers() -> list[tuple[str, str, str, str]]:
    """(name, base URL, key, model) in the order to try."""
    setup_env()
    providers = []
    if os.environ.get("AISA_API_KEY") and "AIsa" not in _skipped:
        providers.append(("AIsa", _https(os.environ.get("AISA_BASE_URL") or AISA_BASE_URL, "AISA_BASE_URL"),
                          os.environ["AISA_API_KEY"], _model(os.environ.get("AISA_MODEL") or os.environ.get("LLM_MODEL"))))
    if os.environ.get("LLM_API_KEY"):
        base = os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL
        name = "OpenAI" if base == DEFAULT_BASE_URL else "LLM_BASE_URL"
        providers.append((name, _https(base, "LLM_BASE_URL"), os.environ["LLM_API_KEY"],
                          _model(os.environ.get("LLM_MODEL"))))
    if not providers:
        raise SignoffError("LLM_API_KEY is empty. Add your key to .env (see .env.example).")
    return providers


def last_provider() -> tuple[str, str]:
    """The provider that answered the last call, and why an earlier one was skipped (or "")."""
    return _last["provider"], _last["note"]


def _post(url: str, headers: dict, payload: dict) -> requests.Response:
    return requests.post(url, headers=headers, json=payload, timeout=TIMEOUT)


def _error_detail(response: requests.Response) -> str:
    try:
        message = response.json().get("error", {}).get("message", "")
    except (ValueError, AttributeError):
        message = ""
    return str(message)[:200]


def _complete_with(name: str, base: str, key: str, model: str, messages: list[dict]) -> str:
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
    if name not in _no_temperature:
        payload["temperature"] = 0
    try:
        response = _post(f"{base}/chat/completions", headers, payload)
        if response.status_code == 400 and "temperature" in _error_detail(response).lower():
            _no_temperature.add(name)
            payload.pop("temperature", None)
            response = _post(f"{base}/chat/completions", headers, payload)
    except requests.Timeout as exc:
        raise _ProviderError(name, "did not answer in time", retry_elsewhere=True) from exc
    except requests.RequestException as exc:
        raise _ProviderError(name, f"unreachable ({type(exc).__name__})", retry_elsewhere=True) from exc
    if response.status_code != 200:
        detail = f"HTTP {response.status_code} {_error_detail(response)}".strip()
        raise _ProviderError(name, detail, retry_elsewhere=response.status_code in FALLBACK_STATUS,
                             permanent=response.status_code in (401, 402, 403, 404))
    try:
        return response.json()["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise _ProviderError(name, "returned an unexpected response", retry_elsewhere=True) from exc


class _ProviderError(Exception):
    def __init__(self, name: str, detail: str, retry_elsewhere: bool = False, permanent: bool = False):
        super().__init__(f"{name}: {detail}")
        self.name, self.detail, self.retry_elsewhere, self.permanent = name, detail, retry_elsewhere, permanent


def _complete(messages: list[dict]) -> str:
    providers = _providers()
    notes = [f"{name} skipped ({why})" for name, why in _skipped.items()]
    for i, (name, base, key, model) in enumerate(providers):
        try:
            content = _complete_with(name, base, key, model, messages)
            _last.update(provider=f"{name} ({model})", note="; ".join(notes))
            return content
        except _ProviderError as exc:
            if exc.permanent and i < len(providers) - 1:
                _skipped[name] = exc.detail.split(". ")[0][:100]  # e.g. AIsa needs a top-up: stop asking it
            if exc.retry_elsewhere and i < len(providers) - 1:
                notes.append(f"{name} refused ({exc.detail.split('. ')[0][:100]})")
                continue
            if "did not answer in time" in exc.detail:
                raise SignoffError("The LLM did not answer in time. Try again.") from None
            raise SignoffError(f"LLM request failed ({exc}).") from None
    raise SignoffError("No LLM provider answered.")


def chat_json(system: str, user: str, schema: type[BaseModel]) -> BaseModel:
    """Ask for JSON matching `schema`. Retries once with the validation error if the reply is invalid."""
    instructions = (
        f"{system}\n\nReply with one JSON object only, matching this JSON schema:\n"
        f"{json.dumps(schema.model_json_schema())}"
    )
    messages = [{"role": "system", "content": instructions}, {"role": "user", "content": user}]
    last_error = ""
    for attempt in range(2):
        content = _complete(messages)
        try:
            return schema.model_validate_json(content)
        except ValidationError as exc:
            last_error = str(exc).splitlines()[0][:300] if str(exc) else "invalid JSON"
            if attempt == 0:
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": f"That reply was not valid: {last_error}. "
                                                "Reply again with JSON only, matching the schema."},
                ]
    raise SignoffError(f"The LLM did not return valid JSON after a retry ({last_error}).")
