"""Signoff backend: implements the Contract in CLAUDE.md. The UI imports only this module.

Implemented so far: list_prs, extract, check. sign_off, audit, graph, metrics and ask follow.
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

from signoff import entire_io, llm, verdicts
from signoff import memory as team_memory
from signoff.config import CACHE_DIR
from signoff.models import Decision, PRSummary, SignoffError, SnykFinding, Verdict, require_checkpoint_id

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

    def judge(pair: tuple[Decision, list]) -> Verdict:
        decision, items = pair
        raw = llm.chat_json(verdicts.VERDICT_PROMPT, verdicts.prompt_for(decision, items), verdicts.LLMVerdict)
        snyk = _snyk_for(decision)
        verdict, evidence = verdicts.apply_rules(raw, items, snyk)
        return Verdict(**decision.model_dump(), verdict=verdict, evidence=evidence, snyk=snyk)

    with ThreadPoolExecutor(max_workers=min(6, len(decisions))) as pool:
        return list(pool.map(judge, zip(decisions, recalled)))
