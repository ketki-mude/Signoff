"""sign_off(): precedent IDs, validation, idempotency. Cognee and the LLM are faked."""

import pytest

from signoff import core
from signoff.memory import parse_document, to_document
from signoff.models import Decision, SignoffError, Verdict

D5 = Decision(id="PR1-D5", decision="No pagination; LIMIT 1000", why="Agent: 'pagination can come later'",
              files=["api/export.py:24-31"], checkpoint="01K9Q3V7M2X8T4R6N0B5C1D2E3")


@pytest.fixture
def fakes(monkeypatch):
    state = {"stored": [], "improved": 0, "verdict": "new", "precedents": []}
    monkeypatch.setattr(core, "extract", lambda checkpoint, refresh=False: [D5])
    monkeypatch.setattr(core, "precedents", lambda: state["precedents"])
    monkeypatch.setattr(core, "_verdicts", lambda ds, memory=True: [
        Verdict(**ds[0].model_dump(), verdict=state["verdict"])])
    monkeypatch.setattr(core.team_memory, "add_precedent", lambda item: state["stored"].append(item))

    def improve(dataset):
        state["improved"] += 1

    monkeypatch.setattr(core.team_memory, "improve", improve)
    return state


def test_next_precedent_id_continues_after_seeds():
    assert core._next_precedent_id([{"id": "P03"}, {"id": "P12"}, {"id": "P07"}]) == "P-13"
    assert core._next_precedent_id([{"id": "P12"}, {"id": "P-13"}]) == "P-14"
    assert core._next_precedent_id([]) == "P-1"


def test_sign_off_stores_precedent_and_improves(fakes):
    fakes["precedents"] = [{"id": "P03"}, {"id": "P12"}]
    v = core.sign_off(1, "PR1-D5", "k.mude")
    assert (v.verdict, v.precedent_id, [e.id for e in v.evidence]) == ("cleared", "P-13", ["P-13"])
    stored = fakes["stored"][0]
    assert stored.id == "P-13" and stored.type == "precedent" and "PR1-D5" in stored.related
    assert fakes["improved"] == 1


def test_stored_precedent_round_trips_through_cognee_document(fakes, monkeypatch):
    core.sign_off(1, "PR1-D5", "k.mude")
    item = parse_document(to_document(fakes["stored"][0]), "signoffs")
    monkeypatch.setattr(core.team_memory, "stored_items", lambda dataset: [item])
    monkeypatch.undo()  # restore the real precedents()
    monkeypatch.setattr(core.team_memory, "stored_items", lambda dataset: [item])
    [p] = core.precedents()
    assert (p["id"], p["reviewer"], p["pr_id"], p["decision_id"]) == ("P-1", "k.mude", 1, "PR1-D5")
    assert p["checkpoint"] == D5.checkpoint and p["at"].endswith("Z")


@pytest.mark.parametrize("verdict", ["conflict", "cleared"])
def test_only_new_decisions_can_be_signed_off(fakes, verdict):
    fakes["verdict"] = verdict
    with pytest.raises(SignoffError, match="Only 'new'"):
        core.sign_off(1, "PR1-D5", "k.mude")
    assert fakes["stored"] == []


def test_sign_off_is_idempotent(fakes):
    fakes["precedents"] = [{"id": "P-13", "decision_id": "PR1-D5"}]
    core.sign_off(1, "PR1-D5", "k.mude")
    assert fakes["stored"] == []


@pytest.mark.parametrize("reviewer", ["", "   ", "x; rm -rf /", "a" * 61, "<script>"])
def test_reviewer_is_validated(fakes, reviewer):
    with pytest.raises(SignoffError, match="reviewer"):
        core.sign_off(1, "PR1-D5", reviewer)


def test_unknown_decision(fakes):
    with pytest.raises(SignoffError, match="not part of PR #1"):
        core.sign_off(1, "PR1-D9", "k.mude")


def test_improve_failure_does_not_lose_the_sign_off(fakes, monkeypatch):
    def broken(dataset):
        raise SignoffError("Cognee improve failed")

    monkeypatch.setattr(core.team_memory, "improve", broken)
    assert core.sign_off(1, "PR1-D5", "k.mude").precedent_id == "P-1"
    assert len(fakes["stored"]) == 1
