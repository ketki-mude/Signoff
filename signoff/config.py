"""Process configuration. Call setup_env() before importing cognee.

- Reads .env (gitignored). Empty values are dropped so library defaults apply:
  cognee would otherwise take LLM_MODEL= as an empty model name.
- Points Cognee's storage at .cache/cognee/ so memory survives restarts and venv rebuilds.
- Maps our LLM_BASE_URL to Cognee's LLM_ENDPOINT.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
CACHE_DIR = REPO_ROOT / ".cache"
COGNEE_DIR = CACHE_DIR / "cognee"

_done = False


def setup_env() -> None:
    global _done
    if _done:
        return

    env_file = REPO_ROOT / ".env"
    file_values = dotenv_values(env_file) if env_file.is_file() else {}
    for key, value in file_values.items():
        if value is not None and value.strip():
            os.environ[key] = value.strip()
    # Empty values (from .env or the shell) must not override library defaults.
    ours = set(file_values) | {k for k in os.environ if k.startswith(("LLM_", "EMBEDDING_"))}
    for key in ours:
        if key in os.environ and not os.environ[key].strip():
            del os.environ[key]

    if os.environ.get("LLM_BASE_URL") and not os.environ.get("LLM_ENDPOINT"):
        os.environ["LLM_ENDPOINT"] = os.environ["LLM_BASE_URL"]

    os.environ.setdefault("SYSTEM_ROOT_DIRECTORY", str(COGNEE_DIR / "system"))
    os.environ.setdefault("DATA_ROOT_DIRECTORY", str(COGNEE_DIR / "data"))
    os.environ.setdefault("CACHE_ROOT_DIRECTORY", str(COGNEE_DIR / "cache"))
    os.environ.setdefault("LOG_LEVEL", "ERROR")
    # We don't use Cognee's per-conversation session memory; its turn analysis adds an
    # LLM call per answer. Long-term memory (datasets on disk) is unaffected.
    os.environ.setdefault("CACHING", "false")

    # Cognee loads a .env on import with override=True, which would re-apply the empty
    # values dropped above. Everything it needs is already in os.environ, so point it
    # at an empty file instead.
    COGNEE_DIR.mkdir(parents=True, exist_ok=True)
    empty_env = COGNEE_DIR / "empty.env"
    empty_env.touch(exist_ok=True)
    os.environ["COGNEE_ENV_FILE"] = str(empty_env)

    _done = True


def llm_key_present() -> bool:
    setup_env()
    return bool(os.environ.get("LLM_API_KEY"))
