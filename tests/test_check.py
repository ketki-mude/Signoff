"""check() and the Verdict rules. Cognee and the LLM are faked; no network."""

import pytest

from signoff import core, verdicts
from signoff.memory import MemoryItem
from signoff.models import Decision, SnykFinding
from signoff.verdicts import LLMVerdict, apply_rules

INC = MemoryItem(id="INC-104", type="incident", title="t", text="limiter removed")
STD = MemoryItem(id="STD-2", type="standard", title="t", text="auth must be rate limited")
PRE = MemoryItem(id="P12", type="precedent", title="t", text="cache approved")
TCK = MemoryItem(id="TCK-311", type="ticket", title="t", text="customers report orders")


def raw(verdict, ids):
    return LLMVerdict(reason="r", verdict=verdict, evidence_ids=ids)


# --- evidence-ID filtering ---------------------------------------------------

def test_invented_ids_are_dropped():
    verdict, evidence = apply_rules(raw("conflict", ["INC-104", "INC-999", "STD-77"]), [INC, STD])
    assert verdict == "conflict" and [e.id for e in evidence] == ["INC-104"]


def test_only_invented_ids_means_new():
    verdict, evidence = apply_rules(raw("cleared", ["P99"]), [INC, STD, PRE])
    assert verdict == "new" and evidence == []


def test_evidence_text_comes_from_recall_not_llm():
    _, evidence = apply_rules(raw("cleared", ["P12"]), [PRE])
    assert evidence[0].text == "cache approved" and evidence[0].type == "precedent"


# --- verdict rules -----------------------------------------------------------

def test_cleared_needs_precedent_or_standard():
    assert apply_rules(raw("cleared", ["TCK-311", "INC-104"]), [TCK, INC])[0] == "new"
    assert apply_rules(raw("cleared", ["P12"]), [PRE])[0] == "cleared"
    assert apply_rules(raw("cleared", ["STD-2"]), [STD])[0] == "cleared"


def test_conflict_needs_incident_or_standard():
    assert apply_rules(raw("conflict", ["P12"]), [PRE])[0] == "new"
    verdict, evidence = apply_rules(raw("conflict", ["STD-2", "INC-104", "TCK-311"]), [INC, STD, TCK])
    assert verdict == "conflict" and [e.id for e in evidence] == ["STD-2", "INC-104", "TCK-311"]


def test_new_has_no_evidence():
    assert apply_rules(raw("new", ["P12"]), [PRE]) == ("new", [])


@pytest.mark.parametrize("severity,expected", [("high", "conflict"), ("critical", "conflict"),
                                               ("medium", "cleared"), ("low", "cleared")])
def test_high_snyk_finding_is_never_cleared(severity, expected):
    snyk = SnykFinding(severity=severity, rule="python/Example", line=14)
    assert apply_rules(raw("cleared", ["P12"]), [PRE], snyk)[0] == expected


# --- check() -----------------------------------------------------------------

DECISIONS = [
    Decision(id="PR1-D1", decision="Cache the order list", why="Agent: 'same list'",
             files=["api/orders.py:41-58"], checkpoint="01K9Q3V7M2X8T4R6N0B5C1D2E3"),
    Decision(id="PR1-D4", decision="Removed rate limiter from /login", why="Agent: 'tests were slow'",
             files=["api/login.py:12-18"], checkpoint="01K9Q3V7M2X8T4R6N0B5C1D2E3"),
]


@pytest.fixture
def fakes(monkeypatch):
    state = {"recalls": 0, "queries": None}

    def recall_many(queries, datasets=None, top_k=5):
        state["recalls"] += 1
        state["queries"] = queries
        return [[PRE], [INC, STD]]

    def chat_json(system, user, schema):
        if "rate limiter" in user:
            return LLMVerdict(reason="r", verdict="conflict", evidence_ids=["INC-104", "STD-2", "INC-999"])
        return LLMVerdict(reason="r", verdict="cleared", evidence_ids=["P12"])

    monkeypatch.setattr(core.team_memory, "recall_many", recall_many)
    monkeypatch.setattr(core.llm, "chat_json", chat_json)
    monkeypatch.setattr(core, "precedents", lambda: [{"id": "P-13", "decision_id": "PR1-D4"}])
    return state


def test_check_uses_live_recall_and_filters_ids(fakes):
    results = core.check(DECISIONS)
    assert [(v.id, v.verdict, [e.id for e in v.evidence]) for v in results] == [
        ("PR1-D1", "cleared", ["P12"]),
        ("PR1-D4", "conflict", ["INC-104", "STD-2"]),
    ]
    assert [v.precedent_id for v in results] == [None, "P-13"]
    assert fakes["queries"][1].startswith("Removed rate limiter") and "tests were slow" in fakes["queries"][1]


def test_check_is_never_cached(fakes):
    core.check(DECISIONS)
    core.check(DECISIONS)
    assert fakes["recalls"] == 2


def test_memory_off_never_calls_cognee(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("Cognee must not be called with memory=False")

    monkeypatch.setattr(core.team_memory, "recall_many", boom)
    monkeypatch.setattr(core.llm, "chat_json", boom)
    results = core.check(DECISIONS, memory=False)
    assert [v.verdict for v in results] == ["new", "new"]
    assert all(v.evidence == [] for v in results)


def test_check_accepts_dicts_from_the_ui(fakes):
    results = core.check([d.model_dump() for d in DECISIONS])
    assert results[0].id == "PR1-D1"


def test_recall_query_includes_reason_and_files():
    q = verdicts.recall_query(DECISIONS[1])
    assert "tests were slow" in q and "api/login.py:12-18" in q
