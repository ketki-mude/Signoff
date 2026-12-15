"""Signoff backend: implements the Contract in CLAUDE.md. The UI imports only this module.

Implemented so far: list_prs, extract, check, sign_off. audit, graph, metrics and ask follow.
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from signoff import entire_io, llm, verdicts
from signoff import memory as team_memory
from signoff.config import CACHE_DIR
from signoff.memory import MemoryItem
from signoff.models import (
    Decision, Evidence, PRSummary, SignoffError, SnykFinding, Verdict, require_checkpoint_id,
)

RECALL_TOP_K = 6

EXTRACT_CACHE_DIR = CACHE_DIR / "extract"
EXTRACT_VERSION = 1  # bump when the extract prompt changes, to invalidate cached results
MAX_TRANSCRIPT_CHARS = 120_000

EXTRACT_PROMPT = """You read a coding agent's session transcript and list the real decisions it made,
so a human reviewer can review decisions instead of the diff.

A decision is a choice a reviewer should know about: what the agent chose, and why.
Rules:
- Return 3 to 8 decisions, in the order they happen in the transcript.
- Leave out trivial edits (typos, renames, formatting, comments, imports) and test runs.
- One decision per distinct choice; never split one choice into several.
- "decision": one short sentence naming the concrete thing (endpoint, file, limit, library, setting).
- "why": the agent's own reason, written as Agent: '<short quote or close paraphrase>'.
  Keep the agent's words, e.g. Agent: 'tests were slow'.
- "files": the files the decision touched, as "path:start-end" when the transcript gives
  line numbers, otherwise just "path".
- Use only what the transcript says. Never invent files, line numbers or reasons."""


class _ExtractedDecision(BaseModel):
    decision: str = Field(min_length=3)
    why: str = Field(min_length=3)
    files: list[str] = Field(default_factory=list)


class _ExtractResult(BaseModel):
    decisions: list[_ExtractedDecision] = Field(min_length=1, max_length=8)


def list_prs() -> list[PRSummary]:
    return [PRSummary.model_validate(entry) for entry in entire_io.pr_entries()]


def pr_for_checkpoint(checkpoint_id: str) -> PRSummary | None:
    return next((pr for pr in list_prs() if pr.checkpoint == checkpoint_id), None)


def get_pr(pr_id: int) -> PRSummary:
    pr = next((p for p in list_prs() if p.pr_id == pr_id), None)
    if pr is None:
        raise SignoffError(f"PR #{pr_id} is not in data/prs.json.")
    return pr


_AUTHOR_LINE = re.compile(r"^\s*author\s.*$", re.MULTILINE)


def _prepare(transcript: str) -> str:
    """What the LLM sees: no author line (name and email aren't needed), trimmed to size."""
    return _trim(_AUTHOR_LINE.sub("  author   (removed)", transcript, count=1))


def _trim(transcript: str) -> str:
    if len(transcript) <= MAX_TRANSCRIPT_CHARS:
        return transcript
    head, tail = 20_000, MAX_TRANSCRIPT_CHARS - 20_000
    return f"{transcript[:head]}\n[... transcript trimmed ...]\n{transcript[-tail:]}"


def _clean_files(files: list[str]) -> list[str]:
    return list(dict.fromkeys(f.strip() for f in files if f and f.strip()))


def extract(checkpoint_id: str, refresh: bool = False) -> list[Decision]:
    """Decisions the agent made in one checkpoint. Cached per checkpoint + transcript hash."""
    checkpoint_id = require_checkpoint_id(checkpoint_id)
    transcript = entire_io.explain(checkpoint_id)
    digest = hashlib.sha256(transcript.encode("utf-8")).hexdigest()

    cache_file = EXTRACT_CACHE_DIR / f"{checkpoint_id}.json"
    if not refresh and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("transcript_sha256") == digest and cached.get("version") == EXTRACT_VERSION:
                return [Decision.model_validate(d) for d in cached["decisions"]]
        except (OSError, ValueError, KeyError):
            pass  # unreadable cache: extract again

    result = llm.chat_json(EXTRACT_PROMPT, _prepare(transcript), _ExtractResult)
    pr = pr_for_checkpoint(checkpoint_id)
    prefix = f"PR{pr.pr_id}" if pr else checkpoint_id[:10]
    decisions = [
        Decision(id=f"{prefix}-D{n}", decision=d.decision.strip(), why=d.why.strip(),
                 files=_clean_files(d.files), checkpoint=checkpoint_id)
        for n, d in enumerate(result.decisions, start=1)
    ]

    EXTRACT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = cache_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": EXTRACT_VERSION, "transcript_sha256": digest,
                               "decisions": [d.model_dump() for d in decisions]}, indent=2),
                   encoding="utf-8")
    tmp.replace(cache_file)
    return decisions


def _snyk_for(decision: Decision) -> SnykFinding | None:
    return None  # filled in by M7 (Snyk findings mapped to the decision's lines)


def check(decisions: list[Decision], memory: bool = True) -> list[Verdict]:
    """Verdict per decision. With memory, every call recalls live from Cognee (never cached).

    memory=False skips Cognee entirely: no evidence, so every decision is "new".
    """
    decisions = [d if isinstance(d, Decision) else Decision.model_validate(d) for d in decisions]
    if not memory:
        return [Verdict(**d.model_dump(), verdict="new", evidence=[], snyk=_snyk_for(d)) for d in decisions]
    if not decisions:
        return []

    recalled = team_memory.recall_many([verdicts.recall_query(d) for d in decisions], top_k=RECALL_TOP_K)
    signed = {p["decision_id"]: p["id"] for p in precedents() if p.get("decision_id")}

    def judge(pair: tuple[Decision, list]) -> Verdict:
        decision, items = pair
        raw = llm.chat_json(verdicts.VERDICT_PROMPT, verdicts.prompt_for(decision, items), verdicts.LLMVerdict)
        snyk = _snyk_for(decision)
        verdict, evidence = verdicts.apply_rules(raw, items, snyk)
        return Verdict(**decision.model_dump(), verdict=verdict, evidence=evidence, snyk=snyk,
                       precedent_id=signed.get(decision.id))

    with ThreadPoolExecutor(max_workers=min(6, len(decisions))) as pool:
        return list(pool.map(judge, zip(decisions, recalled)))


# --- sign-off -----------------------------------------------------------------

_REVIEWER = re.compile(r"[A-Za-z0-9._@ -]{1,60}")
_SIGNOFF_LINE = re.compile(
    r"^Reviewer: (?P<reviewer>.+?) \| PR: (?P<pr_id>\d+) \| Decision ID: (?P<decision_id>\S+) "
    r"\| Checkpoint: (?P<checkpoint>\S+) \| At: (?P<at>\S+)$", re.MULTILINE)


def precedents() -> list[dict]:
    """All precedents stored in Cognee's signoffs dataset. Human sign-offs carry their metadata."""
    out = []
    for item in team_memory.stored_items("signoffs"):
        meta = _SIGNOFF_LINE.search(item.text)
        entry = {"id": item.id, "decision": item.title}
        if meta:
            entry.update(meta.groupdict(), pr_id=int(meta["pr_id"]))
        out.append(entry)
    return out


def _next_precedent_id(existing: list[dict]) -> str:
    numbers = [int(m.group(1)) for p in existing if (m := re.fullmatch(r"P-?(\d+)", p["id"]))]
    return f"P-{max(numbers, default=0) + 1}"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _find_decision(pr_id: int, decision_id: str) -> tuple[PRSummary, Decision]:
    pr = get_pr(pr_id)
    decision = next((d for d in extract(pr.checkpoint) if d.id == decision_id), None)
    if decision is None:
        raise SignoffError(f"Decision {decision_id} is not part of PR #{pr_id}.")
    return pr, decision


def sign_off(pr_id: int, decision_id: str, reviewer: str) -> Verdict:
    """A human approves a "new" decision. It is saved to Cognee as a precedent, so later
    reviews clear the same pattern without a human. Idempotent per decision."""
    reviewer = (reviewer or "").strip()
    if not _REVIEWER.fullmatch(reviewer):
        raise SignoffError("Enter a reviewer name (letters, digits, . _ @ - and spaces, up to 60 characters).")
    pr, decision = _find_decision(pr_id, decision_id)

    existing = precedents()
    already = next((p for p in existing if p.get("decision_id") == decision_id), None)
    if already:
        return check([decision])[0]

    current = check([decision])[0]
    if current.verdict != "new":
        raise SignoffError(f"{decision_id} is '{current.verdict}'. Only 'new' decisions need a human sign-off.")

    precedent_id, at = _next_precedent_id(existing), _now()
    text = (
        f"Human-approved precedent: {decision.decision}\n"
        f"The agent's reason was: {decision.why}\n"
        f"Files: {', '.join(decision.files) or '-'}\n"
        f"Reviewer: {reviewer} | PR: {pr.pr_id} | Decision ID: {decision_id} "
        f"| Checkpoint: {decision.checkpoint} | At: {at}"
    )
    item = MemoryItem(id=precedent_id, type="precedent", title=decision.decision, text=text,
                      related=[decision_id, *decision.files])
    team_memory.add_precedent(item)
    try:
        team_memory.improve("signoffs")  # refine the graph from this feedback; best effort
    except SignoffError:
        pass  # the precedent is already stored; improve only refines it

    return Verdict(**decision.model_dump(), verdict="cleared", snyk=current.snyk, precedent_id=precedent_id,
                   evidence=[Evidence(type="precedent", id=precedent_id, text=text)])
