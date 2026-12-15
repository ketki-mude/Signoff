"""Read Entire checkpoints: the coding agent's transcript behind a change.

Live: `entire checkpoint explain --checkpoint <id> --full --no-pager` (argument list, no
shell, timeout, ID validated first). `--json` exists too but carries metadata only, never
the transcript, so it is used for metadata only.
Fixtures: a PR in data/prs.json may name a file in data/fixtures/, so demos never block.
Search: `entire search --json --compact` finds agent sessions and commits by meaning (best effort).
Why: `entire why <file>:<line> --json` names the commit, checkpoint, agent and model behind a line;
the raw prompt it also returns is never passed on.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from signoff.config import DATA_DIR, REPO_ROOT
from signoff.models import SignoffError, is_valid_checkpoint_id, require_checkpoint_id

FIXTURES_DIR = DATA_DIR / "fixtures"
TIMEOUT_SECONDS = 60
_FIXTURE_NAME = re.compile(r"[A-Za-z0-9_.-]+\.txt")
_SHA = re.compile(r"[0-9a-f]{40}")
_FILE_LINE = re.compile(r"([A-Za-z0-9_][A-Za-z0-9_./-]{0,199}):([1-9][0-9]{0,5})")
SEARCH_TIMEOUT_SECONDS = 30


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


def _git(args: list[str]) -> str:
    exe = shutil.which("git")
    if not exe:
        return ""
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=10,  # noqa: S603
                              check=False, cwd=REPO_ROOT)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def commit_for_checkpoint(checkpoint_id: str) -> tuple[str, str]:
    """(short SHA, subject) of the commit that carries this checkpoint's trailer, or ("", "")."""
    if not is_valid_checkpoint_id(checkpoint_id):
        return "", ""
    out = _git(["log", "-1", "--format=%h %s", f"--grep=Entire-Checkpoint: {checkpoint_id}", "--fixed-strings"])
    sha, _, subject = out.partition(" ")
    return sha, subject


def search(query: str, limit: int = 3) -> list[dict]:
    """Checkpoints matching the question, from Entire's search service (semantic + keyword).

    Best effort: returns [] when Entire is not installed, not logged in or unreachable.
    Commit hits are mapped to their checkpoint through the commit's Entire-Checkpoint trailer.
    """
    query = " ".join(str(query).split())[:200]
    if not query:
        return []
    try:
        out = _run_entire(["search", "--json", "--compact", "--limit", str(int(limit)),
                           "--types", "checkpoints,commits", "--", query])
        results = json.loads(out).get("results", [])
    except (SignoffError, ValueError, AttributeError):
        return []
    hits, seen = [], set()
    for r in results:
        kind, rid = r.get("type"), str(r.get("id", ""))
        checkpoint = rid if kind == "checkpoint" and is_valid_checkpoint_id(rid) else ""
        if kind == "commit" and _SHA.fullmatch(rid):
            trailer = _git(["log", "-1", "--format=%(trailers:key=Entire-Checkpoint,valueonly)", rid])
            checkpoint = trailer if is_valid_checkpoint_id(trailer) else ""
        if checkpoint and checkpoint not in seen:
            seen.add(checkpoint)
            sha, subject = commit_for_checkpoint(checkpoint)
            hits.append({"checkpoint": checkpoint, "commit": sha, "title": subject})
    return hits


def why(target: str) -> dict:
    """The commit, checkpoint, agent and model behind one line of a file in this repo."""
    match = _FILE_LINE.fullmatch(str(target).strip())
    if not match:
        raise SignoffError("Give a file and line in this repo, like signoff/verdicts.py:20.")
    rel, line = match.group(1), match.group(2)
    path = (REPO_ROOT / rel).resolve()
    if ".." in rel.split("/") or REPO_ROOT.resolve() not in path.parents or not path.is_file():
        raise SignoffError(f"{rel} is not a file in this repo.")
    try:
        data = json.loads(_run_entire(["why", f"{rel}:{line}", "--json"]))
    except ValueError as exc:
        raise SignoffError("Entire returned an explanation that is not valid JSON.") from exc
    info = data.get("line") or {}
    keep = ("line_number", "status", "short_commit_sha", "author_time", "checkpoint_id", "agent", "model", "content")
    result = {k: info.get(k) for k in keep}  # never the prompt: it is raw session text
    result["file"] = rel
    if result.get("checkpoint_id") and not is_valid_checkpoint_id(str(result["checkpoint_id"])):
        result["checkpoint_id"] = None
    return result
