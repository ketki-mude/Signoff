"""Contract types shared by signoff/core.py (real backend) and ui/mock_core.py (mock).

These models are the only interface between backend and UI. Change them only when
both people agree. Field names and shapes match the Contract section in CLAUDE.md.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

VerdictKind = Literal["cleared", "conflict", "new"]
EvidenceType = Literal["incident", "standard", "precedent", "ticket", "checkpoint"]


class SignoffError(Exception):
    """Any expected failure (bad input, Cognee/LLM/Entire down, ...).

    The message is written for a human reviewer; the UI shows it as-is.
    """


# --- Checkpoint IDs ---------------------------------------------------------

# ULID: 26 chars of Crockford base32 (no I, L, O, U). First char <= 7 (48-bit timestamp).
_ULID_RE = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")
_HEX12_RE = re.compile(r"[0-9a-f]{12}")


def is_valid_checkpoint_id(value: object) -> bool:
    """True for a 26-char ULID or a 12-char lowercase hex ID. Nothing else."""
    if not isinstance(value, str):
        return False
    return bool(_ULID_RE.fullmatch(value) or _HEX12_RE.fullmatch(value))


def require_checkpoint_id(value: object) -> str:
    """Return the ID if valid, else raise SignoffError. Call before any CLI use."""
    if not is_valid_checkpoint_id(value):
        raise SignoffError(
            "Invalid checkpoint ID. Expected a 26-character ULID or a 12-character hex ID."
        )
    return value  # type: ignore[return-value]


# --- Contract models --------------------------------------------------------


class PRSummary(BaseModel):
    pr_id: int
    title: str
    lines_changed: int
    checkpoint: str


class Decision(BaseModel):
    id: str  # e.g. "PR1-D4"
    decision: str
    why: str
    files: list[str] = Field(default_factory=list)  # e.g. ["api/login.py:12-18"]
    checkpoint: str


class Evidence(BaseModel):
    type: EvidenceType
    id: str  # e.g. "INC-104"; must appear in the Cognee recall results
    text: str


class SnykFinding(BaseModel):
    severity: str  # "low" | "medium" | "high" | "critical"
    rule: str
    line: int


class Verdict(Decision):
    verdict: VerdictKind
    evidence: list[Evidence] = Field(default_factory=list)
    snyk: SnykFinding | None = None
    # The precedent created when a human signed this decision off; None otherwise.
    # Precedents that *cleared* the decision appear in `evidence` with type "precedent".
    precedent_id: str | None = None


class HumanApproval(BaseModel):
    id: str
    decision: str
    reviewer: str
    at: str  # ISO-8601 UTC
    precedent_id: str


class PrecedentCleared(BaseModel):
    id: str
    decision: str
    precedent_ids: list[str]


class Blocked(BaseModel):
    id: str
    decision: str
    evidence_ids: list[str]


class AuditRecord(BaseModel):
    pr_id: int
    human_approved: list[HumanApproval] = Field(default_factory=list)
    precedent_cleared: list[PrecedentCleared] = Field(default_factory=list)
    blocked: list[Blocked] = Field(default_factory=list)
    checkpoints: list[str] = Field(default_factory=list)
    generated_at: str  # ISO-8601 UTC


class GraphNode(BaseModel):
    id: str
    label: str
    type: str  # "decision" | "file" | one of EvidenceType


class GraphEdge(BaseModel):
    source: str
    target: str
    label: str


class Graph(BaseModel):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class Review(BaseModel):
    pr_id: int
    at: str  # ISO-8601 UTC
    decisions: int
    cleared: int
    conflict: int
    new: int
    human_seconds: int
    sample: bool = False  # True for synthetic history from data/sample_reviews.csv, never a live review


class Week(BaseModel):
    week: str  # Monday of the week, YYYY-MM-DD
    reviews: int
    decisions: int
    cleared: int
    human_seconds: int
    sample_reviews: int = 0
    auto_cleared_pct: float = 0.0  # 0-100


class Metrics(BaseModel):
    reviews: list[Review] = Field(default_factory=list)
    auto_cleared_pct: float = 0.0  # 0-100: cleared decisions / all decisions across reviews
    weekly: list[Week] = Field(default_factory=list)  # aggregated by the store (Hotdata SQL or SQLite)


class Source(BaseModel):
    type: EvidenceType
    id: str


class Answer(BaseModel):
    answer: str
    sources: list[Source] = Field(default_factory=list)
