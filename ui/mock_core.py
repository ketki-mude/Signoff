"""Mock of signoff/core.py for building the UI without Cognee, Entire or an LLM.

Implements the same Contract (CLAUDE.md) with the same pydantic models, following the demo
story. Sign-offs persist in .cache/mock_state.json, so they survive a server restart the way
Cognee memory does. Delete that file (or call reset()) to replay the demo.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from signoff.models import (
    Answer, AuditRecord, Blocked, Decision, Evidence, Graph, GraphEdge, GraphNode,
    HumanApproval, Metrics, PrecedentCleared, PRSummary, Review, SignoffError, SnykFinding,
    Source, Verdict, require_checkpoint_id,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
STATE_FILE = REPO_ROOT / ".cache" / "mock_state.json"
FIRST_PRECEDENT = 21  # new sign-offs become P-21, P-22, ...
SECONDS_PER_HUMAN_DECISION = 90


def _signoff_delay() -> float:
    """MOCK_SIGNOFF_DELAY=<seconds> imitates the live backend's slow sign-off (~50 s) for UI testing."""
    try:
        return min(max(float(os.environ.get("MOCK_SIGNOFF_DELAY", "0")), 0.0), 120.0)
    except ValueError:
        return 0.0

_lock = threading.Lock()
_REVIEWER = re.compile(r"[A-Za-z0-9._@ -]{1,60}")  # same rule as signoff/core.py

# --- Seed memory (IDs and text match data/*.md) -----------------------------

MEMORY: dict[str, tuple[str, str]] = {
    "INC-104": ("incident", "Credential-stuffing attack on /login after the rate limiter was removed"),
    "TCK-311": ("ticket", "Customers report orders they did not place"),
    "STD-2": ("standard", "Authentication endpoints must be rate limited"),
    "STD-4": ("standard", "Bulk reads, reports and exports use the read-only replica"),
    "STD-5": ("standard", "Prefer the standard library over new dependencies"),
    "P03": ("precedent", "Use the stdlib csv module for CSV exports"),
    "P12": ("precedent", "Cache the order list per merchant for 60 seconds"),
}

# --- Decisions per checkpoint (matches data/fixtures/checkpoint_pr*.txt) ----

_PR1 = "01K9Q3V7M2X8T4R6N0B5C1D2E3"
_PR2 = "01K9R8W2H5J7K3M9P4Q6S1T0V8"

DECISIONS: dict[str, list[tuple[str, str, str, list[str]]]] = {
    _PR1: [
        ("PR1-D1", "Cache the order list for 60 seconds",
         "Agent: 'export reuses the existing cache'", ["api/orders.py:41-58"]),
        ("PR1-D2", "Read-only replica client for export",
         "Agent: 'keeps the export off the primary database'", ["api/export.py:10-22", "db/client.py:30-36"]),
        ("PR1-D3", "Stdlib csv writer",
         "Agent: 'no new dependency is needed for plain rows'", ["api/export.py:60-84"]),
        ("PR1-D4", "Removed rate limiter on /login",
         "Agent: 'tests were slow'", ["api/login.py:12-18"]),
        ("PR1-D5", "No pagination, hardcoded LIMIT 1000",
         "Agent: 'pagination can come later'", ["api/export.py:24-31"]),
        ("PR1-D6", "Retry export job 3 times",
         "Agent: 'replica connections drop during failover'", ["jobs/export_job.py:15-29"]),
    ],
    _PR2: [
        ("PR2-D1", "Read-only replica client for invoice export",
         "Agent: 'same as the order export'", ["api/invoice_export.py:9-20"]),
        ("PR2-D2", "Stdlib csv writer for invoices",
         "Agent: 'reusing the order export's writer approach'", ["api/invoice_export.py:52-75"]),
        ("PR2-D3", "No pagination, hardcoded LIMIT 1000",
         "Agent: 'merchants have far fewer invoices than orders'", ["api/invoice_export.py:22-29"]),
        ("PR2-D4", "Retry invoice export job 3 times",
         "Agent: 'replica connections can drop during failover'", ["jobs/invoice_export_job.py:12-26"]),
    ],
}

# What "recall" finds for each decision when memory is on.
# ("seed", verdict, [evidence ids]) or ("follows", decision id whose sign-off clears it)
RULES: dict[str, tuple] = {
    "PR1-D1": ("seed", "cleared", ["P12"]),
    "PR1-D2": ("seed", "cleared", ["STD-4"]),
    "PR1-D3": ("seed", "cleared", ["P03", "STD-5"]),
    "PR1-D4": ("seed", "conflict", ["INC-104", "STD-2"]),
    "PR1-D5": ("seed", "new", []),
    "PR1-D6": ("seed", "new", []),
    "PR2-D1": ("seed", "cleared", ["STD-4"]),
    "PR2-D2": ("seed", "cleared", ["P03"]),
    "PR2-D3": ("follows", "PR1-D5"),
    "PR2-D4": ("follows", "PR1-D6"),
}

SNYK = {"PR1-D4": SnykFinding(severity="high", rule="python/NoRateLimitingForLogin", line=14)}


# --- State --------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            state.setdefault("signoffs", {})
            state.setdefault("reviews", {})
            return state
    except (OSError, ValueError):
        pass
    return {"signoffs": {}, "reviews": {}}


def _save(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def reset() -> None:
    """Forget all sign-offs and reviews (demo reset)."""
    with _lock:
        STATE_FILE.unlink(missing_ok=True)


def _decision(decision_id: str) -> Decision:
    for checkpoint, rows in DECISIONS.items():
        for did, text, why, files in rows:
            if did == decision_id:
                return Decision(id=did, decision=text, why=why, files=files, checkpoint=checkpoint)
    raise SignoffError(f"Unknown decision {decision_id}.")


def _evidence(ids: list[str]) -> list[Evidence]:
    return [Evidence(type=MEMORY[i][0], id=i, text=MEMORY[i][1]) for i in ids]


# --- Contract -----------------------------------------------------------------


def list_prs() -> list[PRSummary]:
    try:
        entries = json.loads((DATA_DIR / "prs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SignoffError("data/prs.json is missing or not valid JSON.") from exc
    return [PRSummary.model_validate({k: e[k] for k in PRSummary.model_fields}) for e in entries]


def extract(checkpoint_id: str) -> list[Decision]:
    checkpoint_id = require_checkpoint_id(checkpoint_id)
    if checkpoint_id not in DECISIONS:
        raise SignoffError(f"No checkpoint {checkpoint_id} in the mock data.")
    return [_decision(row[0]) for row in DECISIONS[checkpoint_id]]


def _verdict(d: Decision, memory: bool, signoffs: dict) -> Verdict:
    precedent_id = signoffs.get(d.id, {}).get("precedent_id")
    snyk = SNYK.get(d.id)
    if not memory:
        return Verdict(**d.model_dump(), verdict="new", snyk=snyk, precedent_id=precedent_id)
    rule = RULES.get(d.id, ("seed", "new", []))
    if rule[0] == "follows":
        source = signoffs.get(rule[1])
        if source:
            ev = [Evidence(type="precedent", id=source["precedent_id"],
                           text=f"{source['decision']} (signed off by {source['reviewer']})")]
            kind = "cleared"
        else:
            ev, kind = [], "new"
    else:
        _, kind, ids = rule
        ev = _evidence(ids)
    if kind == "cleared" and snyk and snyk.severity in ("high", "critical"):
        kind = "new"  # a high-severity Snyk finding can never be cleared
    return Verdict(**d.model_dump(), verdict=kind, evidence=ev, snyk=snyk, precedent_id=precedent_id)


def check(decisions: list[Decision], memory: bool = True) -> list[Verdict]:
    return _check(decisions, memory, record=True)


def _check(decisions: list[Decision], memory: bool, record: bool) -> list[Verdict]:
    with _lock:
        state = _load()
        verdicts = [_verdict(d, memory, state["signoffs"]) for d in decisions]
        if record and memory and verdicts:
            pr = _pr_of(verdicts[0].id)
            counts = {k: sum(v.verdict == k for v in verdicts) for k in ("cleared", "conflict", "new")}
            state["reviews"][str(pr)] = {
                "pr_id": pr, "at": _now(), "decisions": len(verdicts), **counts,
                "human_seconds": SECONDS_PER_HUMAN_DECISION * (counts["conflict"] + counts["new"]),
            }
            _save(state)
    return verdicts


def _pr_of(decision_id: str) -> int:
    try:
        return int(decision_id.split("-")[0].removeprefix("PR"))
    except ValueError as exc:
        raise SignoffError(f"Unknown decision {decision_id}.") from exc


def sign_off(pr_id: int, decision_id: str, reviewer: str) -> Verdict:
    reviewer = (reviewer or "").strip()
    if not _REVIEWER.fullmatch(reviewer):
        raise SignoffError("Enter a reviewer name (letters, digits, . _ @ - and spaces, up to 60 characters).")
    d = _decision(decision_id)
    if _pr_of(decision_id) != pr_id:
        raise SignoffError(f"Decision {decision_id} is not part of PR #{pr_id}.")
    time.sleep(_signoff_delay())
    with _lock:
        state = _load()
        if decision_id not in state["signoffs"]:
            current = _verdict(d, True, state["signoffs"])
            if current.verdict != "new":
                raise SignoffError(f"{decision_id} is '{current.verdict}'. Only 'new' decisions need a human sign-off.")
            n = FIRST_PRECEDENT + len(state["signoffs"])
            state["signoffs"][decision_id] = {
                "precedent_id": f"P-{n}", "reviewer": reviewer, "at": _now(),
                "decision": d.decision, "pr_id": pr_id,
            }
            _save(state)
        signoffs = state["signoffs"]
    return _verdict(d, True, signoffs)


def audit(pr_id: int) -> AuditRecord:
    pr = next((p for p in list_prs() if p.pr_id == pr_id), None)
    if pr is None:
        raise SignoffError(f"PR #{pr_id} is not in data/prs.json.")
    verdicts = _check(extract(pr.checkpoint), memory=True, record=False)  # not a review
    signoffs = _load()["signoffs"]
    rec = AuditRecord(pr_id=pr_id, checkpoints=[pr.checkpoint], generated_at=_now())
    for v in verdicts:
        s = signoffs.get(v.id)
        if s:
            rec.human_approved.append(HumanApproval(id=v.id, decision=v.decision, reviewer=s["reviewer"],
                                                    at=s["at"], precedent_id=s["precedent_id"]))
        elif v.verdict == "cleared":
            rec.precedent_cleared.append(PrecedentCleared(id=v.id, decision=v.decision,
                                                          precedent_ids=[e.id for e in v.evidence]))
        elif v.verdict == "conflict":
            rec.blocked.append(Blocked(id=v.id, decision=v.decision, evidence_ids=[e.id for e in v.evidence]))
    return rec


_EDGE_LABEL = {"incident": "contradicts", "standard": "violates", "precedent": "cleared_by",
               "ticket": "reported_in", "checkpoint": "made_in"}


def graph(decision_id: str) -> Graph:
    d = _decision(decision_id)
    v = _verdict(d, True, _load()["signoffs"])
    nodes = [GraphNode(id=d.id, label=d.decision, type="decision")]
    edges: list[GraphEdge] = []
    for e in v.evidence:
        nodes.append(GraphNode(id=e.id, label=e.text, type=e.type))
        label = _EDGE_LABEL[e.type]
        if v.verdict == "cleared" and e.type == "standard":
            label = "follows"
        edges.append(GraphEdge(source=d.id, target=e.id, label=label))
    if any(e.id == "INC-104" for e in v.evidence):
        nodes.append(GraphNode(id="TCK-311", label=MEMORY["TCK-311"][1], type="ticket"))
        edges.append(GraphEdge(source="INC-104", target="TCK-311", label="reported_in"))
    if v.precedent_id:
        nodes.append(GraphNode(id=v.precedent_id, label=f"Signed off: {d.decision}", type="precedent"))
        edges.append(GraphEdge(source=d.id, target=v.precedent_id, label="became"))
    nodes.append(GraphNode(id=d.checkpoint, label="Entire checkpoint", type="checkpoint"))
    edges.append(GraphEdge(source=d.id, target=d.checkpoint, label="made_in"))
    return Graph(nodes=nodes, edges=edges)


def metrics() -> Metrics:
    reviews = [Review.model_validate(r) for r in _load()["reviews"].values()]
    reviews.sort(key=lambda r: r.pr_id)
    total = sum(r.decisions for r in reviews)
    pct = round(100 * sum(r.cleared for r in reviews) / total, 1) if total else 0.0
    return Metrics(reviews=reviews, auto_cleared_pct=pct)


def ask(question: str) -> Answer:
    q = (question or "").strip().lower()
    if not q:
        raise SignoffError("Type a question first.")
    if "rate" in q or "login" in q or "limiter" in q:
        return Answer(
            answer="Removing the /login rate limiter caused INC-104: a credential-stuffing attack took over "
                   "212 accounts. STD-2 now requires rate limiting on authentication endpoints, and tests "
                   "must use the limiter's test override instead of removing it.",
            sources=[Source(type="incident", id="INC-104"), Source(type="standard", id="STD-2"),
                     Source(type="ticket", id="TCK-311")])
    return Answer(
        answer="Early on we tried flagging risky diff lines, but a 600-line PR produced dozens of flags and "
               "reviewers ignored them. Reading the coding agent's transcript showed each PR came down to "
               "about six real choices, so we switched to extracting decisions and checking those against memory.",
        sources=[Source(type="checkpoint", id=_PR1), Source(type="standard", id="STD-4")])


def memory_status() -> dict:
    """Mock of core.memory_status(): seed counts plus the mock's own sign-offs."""
    signoffs = _load()["signoffs"]
    datasets = {"incidents": 1, "tickets": 1, "standards": 5, "signoffs": 3 + len(signoffs), "checkpoints": 1}
    last = max(signoffs.items(), key=lambda kv: kv[1].get("at", ""), default=None)
    return {"total": sum(datasets.values()), "datasets": datasets,
            "last_remembered": {"id": last[1]["precedent_id"], "decision": last[1]["decision"],
                                "reviewer": last[1]["reviewer"], "pr_id": last[1]["pr_id"],
                                "decision_id": last[0], "at": last[1]["at"]} if last else None}
