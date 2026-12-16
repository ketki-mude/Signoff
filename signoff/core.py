"""Signoff backend: implements the Contract in CLAUDE.md. The UI imports only this module.

Implemented so far: list_prs, extract, check, sign_off, audit, graph, ask. metrics follows.
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from signoff import entire_io, llm, metrics as review_metrics, snyk_io, verdicts
from signoff import memory as team_memory
from signoff.config import CACHE_DIR
from signoff.memory import MemoryItem
from signoff.models import (
    Answer, AuditRecord, Blocked, Decision, Evidence, Graph, GraphEdge, GraphNode, HumanApproval, Metrics,
    PrecedentCleared, PRSummary, SignoffError, SnykFinding, Source, Verdict, require_checkpoint_id,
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
    """The Snyk finding on this decision's lines (from the PR's Snyk scan), if any."""
    pr = pr_for_checkpoint(decision.checkpoint)
    return snyk_io.match(decision, snyk_io.findings_for_pr(pr.pr_id)) if pr else None


def check(decisions: list[Decision], memory: bool = True) -> list[Verdict]:
    """Verdict per decision. With memory, every call recalls live from Cognee (never cached).

    memory=False skips Cognee entirely: no evidence, so every decision is "new".
    A memory-on review of one PR is logged to the metrics store (numbers only, after the verdicts).
    """
    results = _verdicts(decisions, memory)
    if memory:
        _record_review(results)
    return results


def _record_review(results: list[Verdict]) -> None:
    prs = {pr.pr_id for v in results if (pr := pr_for_checkpoint(v.checkpoint))}
    if len(prs) != 1:
        return
    try:
        review_metrics.record(review_metrics.review_row(prs.pop(), results))
    except SignoffError:
        pass  # metrics are best effort; a review never fails because of them


def _verdicts(decisions: list[Decision], memory: bool = True) -> list[Verdict]:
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
        return _verdicts([decision])[0]

    current = _verdicts([decision])[0]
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


# --- audit ------------------------------------------------------------------

AUDIT_LABEL = "Change-review evidence (supports SOC 2 CC8.1)"


def _audit(pr_id: int) -> tuple[AuditRecord, list[Verdict]]:
    pr = get_pr(pr_id)
    results = _verdicts(extract(pr.checkpoint))
    signed = {p["decision_id"]: p for p in precedents() if p.get("pr_id") == pr_id}
    approved = [
        HumanApproval(id=v.id, decision=v.decision, reviewer=signed[v.id]["reviewer"],
                      at=signed[v.id]["at"], precedent_id=signed[v.id]["id"])
        for v in results if v.id in signed
    ]
    record = AuditRecord(
        pr_id=pr_id,
        human_approved=approved,
        precedent_cleared=[
            PrecedentCleared(id=v.id, decision=v.decision, precedent_ids=[e.id for e in v.evidence])
            for v in results if v.verdict == "cleared" and v.id not in signed
        ],
        blocked=[
            Blocked(id=v.id, decision=v.decision, evidence_ids=[e.id for e in v.evidence])
            for v in results if v.verdict == "conflict"
        ],
        checkpoints=[pr.checkpoint],
        generated_at=_now(),
    )
    return record, results


def audit(pr_id: int) -> AuditRecord:
    """What a human approved vs. what precedent cleared vs. what is blocked, for one PR."""
    return _audit(pr_id)[0]


def audit_markdown(pr_id: int) -> str:
    """The audit record as Markdown, for a PR comment or an evidence folder."""
    record, results = _audit(pr_id)
    pr = get_pr(pr_id)

    def d(text: str) -> str:
        return text.rstrip(". ")
    done = {a.id for a in record.human_approved} | {c.id for c in record.precedent_cleared} | {
        b.id for b in record.blocked}
    pending = [v for v in results if v.id not in done]
    lines = [
        f"# {AUDIT_LABEL}", "",
        f"PR #{pr.pr_id}: {pr.title} ({pr.lines_changed} lines changed, {len(results)} decisions)  ",
        f"Agent session: Entire checkpoint {', '.join(record.checkpoints)}  ",
        f"Generated: {record.generated_at}", "",
        "This record shows how each decision in the change was reviewed. It is evidence for a "
        "change-management control; it does not by itself establish compliance.", "",
        f"## Approved by a human ({len(record.human_approved)})",
    ]
    lines += [f"- **{a.id}** {d(a.decision)}: approved by {a.reviewer} at {a.at}, saved as precedent {a.precedent_id}"
              for a in record.human_approved] or ["- none"]
    lines += ["", f"## Cleared by precedent or standard ({len(record.precedent_cleared)})"]
    lines += [f"- **{c.id}** {d(c.decision)}: {', '.join(c.precedent_ids)}" for c in record.precedent_cleared] or ["- none"]
    lines += ["", f"## Blocked: conflicts with team memory ({len(record.blocked)})"]
    lines += [f"- **{b.id}** {d(b.decision)}: {', '.join(b.evidence_ids)}" for b in record.blocked] or ["- none"]
    lines += ["", f"## Waiting for human review ({len(pending)})"]
    lines += [f"- **{v.id}** {d(v.decision)}" for v in pending] or ["- none"]
    return "\n".join(lines) + "\n"


# --- graph ------------------------------------------------------------------

_PR_PREFIX = re.compile(r"PR(\d+)-D\d+")


def _decision_by_id(decision_id: str) -> Decision:
    match = _PR_PREFIX.fullmatch(decision_id or "")
    if not match:
        raise SignoffError(f"Unknown decision ID '{decision_id}'. Expected something like PR1-D4.")
    return _find_decision(int(match.group(1)), decision_id)[1]


_ID_TYPES = (("INC-", "incident"), ("TCK-", "ticket"), ("STD-", "standard"), ("P", "precedent"))


def _type_of(node_id: str) -> str:
    if node_id.startswith("concept:"):
        return "concept"
    return next((kind for prefix, kind in _ID_TYPES if node_id.startswith(prefix)), "checkpoint")


def graph(decision_id: str) -> Graph:
    """Decision -> files and evidence recalled from Cognee -> items those link to."""
    verdict = _verdicts([_decision_by_id(decision_id)])[0]
    nodes: dict[str, GraphNode] = {
        verdict.id: GraphNode(id=verdict.id, label=f"{verdict.id}: {verdict.decision}", type="decision")}
    edges: list[GraphEdge] = []
    for f in verdict.files:
        nodes[f"file:{f}"] = GraphNode(id=f"file:{f}", label=f, type="file")
        edges.append(GraphEdge(source=verdict.id, target=f"file:{f}", label="touches"))

    link = {"cleared": "supported by", "conflict": "conflicts with"}.get(verdict.verdict, "related to")
    datasets = {team_memory.TYPE_TO_DATASET.get(e.type) for e in verdict.evidence} - {None}
    stored = {i.id: i for d in sorted(datasets) for i in team_memory.stored_items(d)}
    for e in verdict.evidence:
        item = stored.get(e.id)
        nodes[e.id] = GraphNode(id=e.id, label=f"{e.id}: {item.title if item else e.text[:60]}", type=e.type)
        edges.append(GraphEdge(source=verdict.id, target=e.id, label=link))
        for ref in (item.related if item else []):
            if ref in (verdict.id, *verdict.files):
                continue
            ref_id = ref if team_memory.find_ids(ref) == [ref] else f"concept:{ref}"
            if ref_id not in nodes:
                nodes[ref_id] = GraphNode(id=ref_id, label=ref, type=_type_of(ref_id))
            edges.append(GraphEdge(source=e.id, target=ref_id, label="related to"))
    if verdict.snyk:
        sid = f"snyk:{verdict.id}"
        nodes[sid] = GraphNode(id=sid, label=f"Snyk {verdict.snyk.severity}: {verdict.snyk.rule}", type="snyk")
        edges.append(GraphEdge(source=verdict.id, target=sid, label="flagged by"))
    return Graph(nodes=list(nodes.values()), edges=edges)


# --- ask --------------------------------------------------------------------

ASK_PROMPT = """You answer a question about the team's engineering memory.
You get answers that Cognee produced from each relevant dataset, and the memory items it recalled.
Write one short, direct answer that combines them. Use only this material; do not guess.
Put the IDs of the items you relied on in source_ids, exactly as given. If the material does not
answer the question, say so plainly and leave source_ids empty."""


class _AskResult(BaseModel):
    answer: str
    source_ids: list[str] = Field(default_factory=list)


def ask(question: str) -> Answer:
    """Answer from Cognee memory (live recall + graph completion), with sources."""
    per_dataset, items = team_memory.answer(question)
    if not per_dataset and not items:
        return Answer(answer="Team memory has nothing on that yet.", sources=[])
    material = "\n".join(f"[{ds} answer] {text}" for ds, text in per_dataset) + "\n\nRecalled items:\n" + \
        "\n".join(f"- ID: {i.id} | type: {i.type} | {i.title}\n  {i.text}" for i in items)
    result = llm.chat_json(ASK_PROMPT, f"Question: {question}\n\n{material}", _AskResult)
    recalled = {i.id: i for i in items}
    sources = [Source(type=recalled[s].type, id=s) for s in dict.fromkeys(result.source_ids) if s in recalled]
    # Entire's search adds the agent sessions behind the answer: real checkpoint IDs, never invented.
    for hit in entire_io.search(question):
        if all(s.id != hit["checkpoint"] for s in sources):
            sources.append(Source(type="checkpoint", id=hit["checkpoint"]))
    return Answer(answer=result.answer.strip(), sources=sources)


def why(target: str) -> dict:
    """Why a line of this repo exists: Entire names the commit, checkpoint, agent and model,
    and live Cognee recall adds what team memory holds about that checkpoint."""
    info = entire_io.why(target)
    info["memory"] = []
    if info.get("checkpoint_id"):
        query = f"Entire checkpoint {info['checkpoint_id']}: {info.get('content') or ''}"
        info["memory"] = [{"id": i.id, "type": i.type, "title": i.title}
                          for i in team_memory.recall(query, top_k=3)]
        info["commit_subject"] = entire_io.commit_for_checkpoint(info["checkpoint_id"])[1]
    return info



def memory_status() -> dict:
    """What team memory holds right now, read from Cognee's own storage: items per dataset, and the
    last precedent a person signed off (the most recent thing Signoff remembered)."""
    datasets = {name: len(team_memory.stored_items(name)) for name in team_memory.SOURCES}
    signed = [p for p in precedents() if p.get("at")]
    last = max(signed, key=lambda p: p["at"]) if signed else None
    keep = ("id", "decision", "reviewer", "pr_id", "decision_id", "at")
    return {"total": sum(datasets.values()), "datasets": datasets,
            "last_remembered": {k: last.get(k) for k in keep} if last else None}

# --- metrics ------------------------------------------------------------------

def metrics() -> Metrics:
    """Reviews logged so far and the share of decisions cleared without a human (0-100).
    Read from Hotdata when configured, else the local SQLite mirror. Never used for verdicts."""
    return review_metrics.load()[0]
