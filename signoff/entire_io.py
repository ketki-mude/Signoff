"""Read Entire checkpoints: the coding agent's transcript behind a change.

Live: `entire checkpoint explain --checkpoint <id> --full --no-pager` (argument list, no
shell, timeout, ID validated first). `--json` exists too but carries metadata only, never
the transcript, so it is used for metadata only.
Fixtures: a PR in data/prs.json may name a file in data/fixtures/, so demos never block.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from signoff.config import DATA_DIR, REPO_ROOT
from signoff.models import SignoffError, require_checkpoint_id

FIXTURES_DIR = DATA_DIR / "fixtures"
TIMEOUT_SECONDS = 60
_FIXTURE_NAME = re.compile(r"[A-Za-z0-9_.-]+\.txt")


def pr_entries() -> list[dict]:
    """Raw entries of data/prs.json (includes the optional 'fixture' field)."""
    try:
        return json.loads((DATA_DIR / "prs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SignoffError("data/prs.json is missing or not valid JSON.") from exc


def fixture_for(checkpoint_id: str) -> Path | None:
    """The fixture file data/prs.json assigns to this checkpoint, if any."""
    for entry in pr_entries():
        if entry.get("checkpoint") == checkpoint_id and entry.get("fixture"):
            name = str(entry["fixture"])
            path = (FIXTURES_DIR / name).resolve()
            if not _FIXTURE_NAME.fullmatch(name) or path.parent != FIXTURES_DIR.resolve():
                raise SignoffError(f"Fixture name '{name}' in data/prs.json is not allowed.")
            if not path.is_file():
                raise SignoffError(f"Fixture data/fixtures/{name} is missing.")
            return path
    return None


def _run_entire(args: list[str]) -> str:
    exe = shutil.which("entire")
    if not exe:
        raise SignoffError("The Entire CLI is not installed or not on PATH.")
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argument list, validated ID, no shell
            [exe, *args], capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
            check=False, cwd=REPO_ROOT,
        )
    except subprocess.TimeoutExpired as exc:
        raise SignoffError(f"Entire did not answer within {TIMEOUT_SECONDS} seconds.") from exc
    except OSError as exc:
        raise SignoffError(f"Could not run the Entire CLI ({type(exc).__name__}).") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise SignoffError(f"Entire failed: {detail[0][:200] if detail else 'no output'}")
    return proc.stdout


def explain(checkpoint_id: str) -> str:
    """Full parsed transcript of a checkpoint (fixture if prs.json names one)."""
    checkpoint_id = require_checkpoint_id(checkpoint_id)
    fixture = fixture_for(checkpoint_id)
    if fixture:
        return fixture.read_text(encoding="utf-8")
    return _run_entire(["checkpoint", "explain", "--checkpoint", checkpoint_id, "--full", "--no-pager"])


def metadata(checkpoint_id: str) -> dict:
    """Checkpoint metadata from `--json` (sessions, agent, model, tokens). No transcript."""
    checkpoint_id = require_checkpoint_id(checkpoint_id)
    if fixture_for(checkpoint_id):
        return {"checkpoint_id": checkpoint_id, "source": "fixture"}
    out = _run_entire(["checkpoint", "explain", "--checkpoint", checkpoint_id, "--json", "--no-pager"])
    try:
        return json.loads(out)
    except ValueError as exc:
        raise SignoffError("Entire returned metadata that is not valid JSON.") from exc
