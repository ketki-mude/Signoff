"""OpenAI-compatible chat client for Signoff's own LLM calls (extract and verdicts).

Configured from .env: LLM_API_KEY, LLM_MODEL (optional), LLM_BASE_URL (optional).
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
DEFAULT_MODEL = "gpt-6-luna"  # same default model Cognee uses, so one key covers both
TIMEOUT = (10, 120)  # connect, read (seconds)

# Some models only accept their default temperature; remember that once seen.
_temperature_supported = True


def _settings() -> tuple[str, str, str]:
    setup_env()
    key = os.environ.get("LLM_API_KEY", "")
    if not key:
        raise SignoffError("LLM_API_KEY is empty. Add your key to .env (see .env.example).")
    base = os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL
    parsed = urlparse(base)
    local = parsed.hostname in ("localhost", "127.0.0.1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and local):
        raise SignoffError("LLM_BASE_URL must be an https:// URL.")
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODEL
    model = model.split("/", 1)[1] if model.startswith("openai/") else model  # Cognee/LiteLLM style
    return base.rstrip("/"), key, model


def _post(url: str, headers: dict, payload: dict) -> requests.Response:
    return requests.post(url, headers=headers, json=payload, timeout=TIMEOUT)


def _error_detail(response: requests.Response) -> str:
    try:
        message = response.json().get("error", {}).get("message", "")
    except (ValueError, AttributeError):
        message = ""
    return str(message)[:200]


def _complete(messages: list[dict]) -> str:
    global _temperature_supported
    base, key, model = _settings()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
    if _temperature_supported:
        payload["temperature"] = 0
    try:
        response = _post(f"{base}/chat/completions", headers, payload)
        if response.status_code == 400 and "temperature" in _error_detail(response).lower():
            _temperature_supported = False
            payload.pop("temperature", None)
            response = _post(f"{base}/chat/completions", headers, payload)
    except requests.Timeout as exc:
        raise SignoffError("The LLM did not answer in time. Try again.") from exc
    except requests.RequestException as exc:
        raise SignoffError(f"Could not reach the LLM ({type(exc).__name__}).") from exc
    if response.status_code != 200:
        raise SignoffError(f"LLM request failed (HTTP {response.status_code}). {_error_detail(response)}".strip())
    try:
        return response.json()["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise SignoffError("The LLM returned an unexpected response.") from exc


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
