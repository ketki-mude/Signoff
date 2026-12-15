"""Verdicts: the LLM judges one decision against items recalled live from Cognee,
then the Verdict rules in CLAUDE.md are enforced in code, whatever the LLM said.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from signoff.memory import MemoryItem
from signoff.models import Decision, Evidence, SnykFinding

VERDICT_PROMPT = """You check one decision from an AI-written pull request against the team's memory.
You get the decision and the memory items recalled for it, each with an ID and a type
(incident, ticket, standard, precedent, checkpoint).

Choose one verdict:
- "cleared": a precedent or standard among the items approves or requires this same kind of choice.
  A precedent approves a pattern: it also covers the same choice applied to another endpoint,
  job or entity. Example: a precedent for "retry the order export job 3 times" clears
  "retry the invoice export job 3 times". But a precedent about a different choice in the same
  area does not: "cache the order list" does not clear "remove pagination from the order list".
- "conflict": an incident or standard among the items says this choice is unsafe or forbidden,
  or an incident was caused by this same kind of change.
- "new": no item speaks to this specific choice.

Rules:
- Use only the items given. Put the IDs that support your verdict in evidence_ids, exactly as given.
- Never invent IDs. If nothing clearly applies, answer "new" with no evidence_ids.
- When unsure between "cleared" and "new", choose "new"; a human will review it.
- reason: one short sentence."""

SUPPORTS = {"precedent", "standard"}           # can clear a decision
CONTRADICTS = {"incident", "standard"}         # can make it a conflict
CONTEXT = {"ticket", "incident", "checkpoint"}  # may be cited next to the above
BLOCKING_SNYK = {"high", "critical"}


class LLMVerdict(BaseModel):
    reason: str
    verdict: Literal["cleared", "conflict", "new"]
    evidence_ids: list[str] = Field(default_factory=list)


def recall_query(decision: Decision) -> str:
    """What we ask Cognee for one decision: the choice, the agent's reason, the files."""
    return f"{decision.decision}. {decision.why}. Files: {', '.join(decision.files)}"


def prompt_for(decision: Decision, items: list[MemoryItem]) -> str:
    lines = [f"Decision: {decision.decision}", f"Why: {decision.why}",
             f"Files: {', '.join(decision.files) or '-'}", "", "Recalled memory items:"]
    for item in items:
        lines.append(f"- ID: {item.id} | type: {item.type} | {item.title}\n  {item.text}")
    if not items:
        lines.append("(none)")
    return "\n".join(lines)


def apply_rules(raw: LLMVerdict, items: list[MemoryItem],
                snyk: SnykFinding | None = None) -> tuple[str, list[Evidence]]:
    """Enforce the Verdict rules on the LLM's answer. Returns (verdict, evidence)."""
    recalled = {i.id: i for i in items}
    # Evidence IDs must come from this recall; anything else was invented and is dropped.
    cited = [recalled[i] for i in dict.fromkeys(raw.evidence_ids) if i in recalled]
    types = {i.type for i in cited}

    verdict = raw.verdict
    if verdict == "cleared" and not types & SUPPORTS:
        verdict = "new"
    if verdict == "conflict" and not types & CONTRADICTS:
        verdict = "new"
    if snyk and snyk.severity.lower() in BLOCKING_SNYK and verdict == "cleared":
        verdict = "conflict"  # a high-severity Snyk finding means it can never be cleared

    if verdict == "new":
        cited = []
    else:
        allowed = (SUPPORTS if verdict == "cleared" else CONTRADICTS) | CONTEXT
        cited = [i for i in cited if i.type in allowed]
    evidence = [Evidence(type=i.type, id=i.id, text=i.text) for i in cited]
    return verdict, evidence
