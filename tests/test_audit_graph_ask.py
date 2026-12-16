"""audit(), graph(), ask() with Cognee and the LLM faked."""

import pytest

from signoff import core
from signoff.memory import MemoryItem
from signoff.models import Decision, Evidence, SignoffError, Verdict

CP = "01K9Q3V7M2X8T4R6N0B5C1D2E3"


def v(i, verdict, ids=(), types=()):
    d = Decision(id=i, decision=f"decision {i}.", why="w", files=["a.py:1-2"], checkpoint=CP)
    ev = [Evidence(type=t, id=e, text="t") for e, t in zip(ids, types)]
    return Verdict(**d.model_dump(), verdict=verdict, evidence=ev)


@pytest.fixture
def fakes(monkeypatch):
    results = [v("PR1-D1", "cleared", ["P12"], ["precedent"]),
               v("PR1-D4", "conflict", ["STD-2", "INC-104"], ["standard", "incident"]),
               v("PR1-D5", "cleared", ["P-13"], ["precedent"]),
               v("PR1-D6", "new")]
    monkeypatch.setattr(core, "extract", lambda cp, refresh=False: [Decision(**r.model_dump()) for r in results])
    monkeypatch.setattr(core, "_verdicts", lambda ds, memory=True: [r for r in results if r.id in {d.id for d in ds}])
    monkeypatch.setattr(core, "precedents", lambda: [
        {"id": "P-13", "decision_id": "PR1-D5", "pr_id": 1, "reviewer": "k.mude", "at": "2026-12-15T22:23:09Z"},
        {"id": "P-20", "decision_id": "PR2-D9", "pr_id": 2, "reviewer": "x", "at": "t"}])
    return results


def test_audit_separates_human_precedent_and_blocked(fakes):
    record = core.audit(1)
    assert [(a.id, a.reviewer, a.precedent_id) for a in record.human_approved] == [("PR1-D5", "k.mude", "P-13")]
    assert [(c.id, c.precedent_ids) for c in record.precedent_cleared] == [("PR1-D1", ["P12"])]
    assert [(b.id, b.evidence_ids) for b in record.blocked] == [("PR1-D4", ["STD-2", "INC-104"])]
    assert record.checkpoints == [CP] and record.generated_at.endswith("Z")


def test_audit_markdown_is_labelled_and_never_claims_compliance(fakes):
    md = core.audit_markdown(1)
    assert md.startswith("# Change-review evidence (supports SOC 2 CC8.1)")
    assert "does not by itself establish compliance" in md
    assert "**PR1-D6** decision PR1-D6" in md and "decision PR1-D5.:" not in md
    assert "compliant" not in md.lower().replace("compliance", "")


def test_graph_links_decision_evidence_and_related(fakes, monkeypatch):
    stored = {"standards": [MemoryItem(id="STD-2", type="standard", title="Rate limit", related=["INC-104", "rate limiting"])],
              "incidents": [MemoryItem(id="INC-104", type="incident", title="Attack", related=["STD-2", "TCK-311"])]}
    monkeypatch.setattr(core.team_memory, "stored_items", lambda d: stored.get(d, []))
    g = core.graph("PR1-D4")
    types = {n.id: n.type for n in g.nodes}
    assert types["PR1-D4"] == "decision" and types["TCK-311"] == "ticket" and types["concept:rate limiting"] == "concept"
    assert ("PR1-D4", "STD-2", "conflicts with") in {(e.source, e.target, e.label) for e in g.edges}


def test_graph_rejects_unknown_ids(fakes):
    with pytest.raises(SignoffError):
        core.graph("DROP TABLE")


def test_ask_drops_invented_sources(monkeypatch):
    items = [MemoryItem(id="INC-104", type="incident", title="t", text="x")]
    monkeypatch.setattr(core.team_memory, "answer", lambda q: ([("incidents", "INC-104 ...")], items))
    monkeypatch.setattr(core.llm, "chat_json", lambda s, u, schema: schema.model_validate(
        {"answer": " Because of INC-104. ", "source_ids": ["INC-104", "STD-99"]}))
    a = core.ask("why?")
    assert a.answer == "Because of INC-104." and [(s.id, s.type) for s in a.sources] == [("INC-104", "incident")]


def test_ask_with_empty_memory(monkeypatch):
    monkeypatch.setattr(core.team_memory, "answer", lambda q: ([], []))
    assert core.ask("anything").sources == []


def test_memory_status_reports_counts_and_last_human_precedent(monkeypatch):
    from signoff.memory import MemoryItem

    items = {"incidents": ["INC-104"], "tickets": ["TCK-311"], "standards": ["STD-1", "STD-2"],
             "signoffs": ["P03", "P-13", "P-14"], "checkpoints": []}
    monkeypatch.setattr(core.team_memory, "stored_items", lambda d: [
        MemoryItem(id=i, type="precedent", title=i, text=i) for i in items[d]])
    monkeypatch.setattr(core, "precedents", lambda: [
        {"id": "P03", "decision": "seed"},
        {"id": "P-13", "decision": "LIMIT 1000", "reviewer": "k", "pr_id": 1, "decision_id": "PR1-D5",
         "at": "2026-12-15T22:30:00Z"},
        {"id": "P-14", "decision": "retry 3 times", "reviewer": "k", "pr_id": 1, "decision_id": "PR1-D6",
         "at": "2026-12-15T22:31:00Z"},
    ])
    status = core.memory_status()
    assert status["total"] == 7 and status["datasets"]["signoffs"] == 3
    assert status["last_remembered"]["id"] == "P-14" and status["last_remembered"]["decision_id"] == "PR1-D6"
