"""Seed data and document format. No Cognee calls here."""

import os

import pytest

from signoff import config, memory
from signoff.memory import (
    SOURCES, MemoryItem, find_ids, parse_document, parse_markdown, seed_items, to_document,
)
from signoff.models import SignoffError


def all_seed_items():
    return [item for dataset in SOURCES for item in seed_items(dataset)]


def test_seed_datasets_match_demo_story():
    ids = {d: [i.id for i in seed_items(d)] for d in SOURCES}
    assert ids["incidents"] == ["INC-104"]
    assert ids["tickets"] == ["TCK-311"]
    assert ids["standards"] == ["STD-1", "STD-2", "STD-3", "STD-4", "STD-5"]
    assert ids["signoffs"] == ["P03", "P07", "P12"]


def test_seed_ids_unique_and_items_complete():
    items = all_seed_items()
    assert len({i.id for i in items}) == len(items)
    for item in items:
        assert item.title and item.text, item.id


VERDICT_DATASETS = ("incidents", "tickets", "standards", "signoffs")  # can clear or block a decision


def test_related_links_point_at_seed_items():
    known = {i.id for i in all_seed_items()}
    for item in [i for d in VERDICT_DATASETS for i in seed_items(d)]:
        for ref in find_ids(", ".join(item.related)):
            assert ref in known, f"{item.id} links to unknown {ref}"


def test_conflict_evidence_links_incident_and_standard():
    by_id = {i.id: i for i in all_seed_items()}
    assert "STD-2" in by_id["INC-104"].related
    assert "INC-104" in by_id["STD-2"].related
    assert "rate limit" in by_id["STD-2"].text.lower()


def test_nothing_in_memory_covers_pagination_or_retries():
    # PR1-D5 (no pagination, LIMIT 1000) and PR1-D6 (retry 3 times) must start out "new".
    # Checkpoint excerpts may mention them: a checkpoint can never clear a decision (verdicts.SUPPORTS).
    for item in [i for d in VERDICT_DATASETS for i in seed_items(d)]:
        blob = f"{item.title} {item.text} {' '.join(item.related)}".lower()
        for word in ("paginat", "limit 1000", "retry", "retries"):
            assert word not in blob, f"{item.id} mentions {word!r}"


def test_document_round_trip():
    item = MemoryItem(id="P-13", type="precedent", title="No pagination on exports",
                      text="Approved by k.m.\nSecond line.", related=["api/export.py", "STD-4"])
    back = parse_document(to_document(item))
    assert back == item


def test_parse_document_rejects_text_without_valid_id():
    assert parse_document("just some chunk text") is None
    assert parse_document("ID: rm -rf /\nType: incident\n\nbody") is None


def test_parse_document_uses_dataset_when_type_missing():
    item = parse_document("ID: STD-4\nTitle: Replica\n\nbody", dataset="standards")
    assert item.type == "standard"


def test_freeform_file_becomes_one_item():
    text = "Checkpoint 01M9XSP9FA01X1G9Q3HTFSBWWD\nWe moved memory from JSON to Markdown seeds."
    items = parse_markdown(text, "checkpoint")
    assert [i.id for i in items] == ["01M9XSP9FA01X1G9Q3HTFSBWWD"]


def test_find_ids():
    assert find_ids("see INC-104 and STD-2, then P-13 and P12; INC-104 again") == [
        "INC-104", "STD-2", "P-13", "P12"]
    assert find_ids("PR1-D4 p95 HTTP 404") == []


def test_memory_calls_need_a_key(monkeypatch):
    monkeypatch.setattr(memory, "llm_key_present", lambda: False)
    with pytest.raises(SignoffError, match="LLM_API_KEY"):
        memory.recall("rate limiter")
    with pytest.raises(SignoffError, match="LLM_API_KEY"):
        memory.load_all()


def test_empty_query_is_rejected():
    with pytest.raises(SignoffError):
        memory.recall("  ")


def test_setup_env_drops_empty_values(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("LLM_PROVIDER=openai\nLLM_MODEL=\nLLM_API_KEY=test-key\n")
    monkeypatch.setattr(os, "environ", {"LLM_ENDPOINT": "", "HOME": "/home/x"})
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(config, "COGNEE_DIR", tmp_path / "cognee")
    monkeypatch.setattr(config, "_done", False)
    config.setup_env()
    env = os.environ
    assert "LLM_MODEL" not in env and "LLM_ENDPOINT" not in env
    assert env["LLM_API_KEY"] == "test-key" and env["HOME"] == "/home/x"
    assert env["SYSTEM_ROOT_DIRECTORY"].startswith(str(tmp_path))
    assert (tmp_path / "cognee" / "empty.env").read_text() == ""


def test_rank_results_merges_datasets_by_distance():
    from types import SimpleNamespace as R

    from signoff.memory import rank_results

    def doc(i, kind):
        return to_document(MemoryItem(id=i, type=kind, title=i, text="body"))

    results = [
        R(text=doc("STD-2", "standard"), dataset_name="standards", score=0.75),
        R(text=doc("INC-104", "incident"), dataset_name="incidents", score=0.61),
        R(text="chunk without an ID header", dataset_name="tickets", score=0.10),
        R(text=doc("STD-2", "standard"), dataset_name="standards", score=0.70),  # better duplicate
        R(text=doc("P12", "precedent"), dataset_name="signoffs", score=0.89),
    ]
    ranked = rank_results(results, top_k=2)
    assert [(i.id, i.score) for i in ranked] == [("INC-104", 0.61), ("STD-2", 0.70)]


def test_checkpoint_excerpt_is_loaded_with_its_id():
    [cp] = seed_items("checkpoints")
    assert cp.id == "01M9XX43SSQ739476V48656JWB" and cp.type == "checkpoint"
    assert cp.title.startswith("Entire checkpoint 01M9XX43SSQ739476V48656JWB")


def test_checkpoints_can_never_clear_or_block():
    from signoff.verdicts import CONTRADICTS, SUPPORTS
    assert "checkpoint" not in SUPPORTS | CONTRADICTS



def test_cognee_calls_share_one_event_loop_across_threads():
    """Regression: the web server calls Cognee from many threads; loop-bound objects must keep working."""
    import asyncio
    import threading

    from signoff import memory

    state = {}

    async def first():
        state["sem"] = asyncio.Semaphore(1)  # bound to the loop it is first used on, like Cognee's
        async with state["sem"]:
            return asyncio.get_running_loop()

    async def again():
        async with state["sem"]:
            return asyncio.get_running_loop()

    loops = [memory._run(first(), "recall")]
    worker = threading.Thread(target=lambda: loops.append(memory._run(again(), "recall")))
    worker.start()
    worker.join(10)
    loops.append(memory._run(again(), "recall"))
    assert len(loops) == 3 and loops[0] is loops[1] is loops[2]


def test_cognee_errors_stay_readable():
    from signoff import memory
    from signoff.models import SignoffError

    async def boom():
        raise RuntimeError("database is locked\nstack line")

    with pytest.raises(SignoffError, match=r"Cognee recall failed \(RuntimeError\)\. database is locked$"):
        memory._run(boom(), "recall")
