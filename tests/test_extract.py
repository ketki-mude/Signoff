import pytest

from signoff import core
from signoff.models import SignoffError

PR1 = "01K9Q3V7M2X8T4R6N0B5C1D2E3"


@pytest.fixture
def fake_llm(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "EXTRACT_CACHE_DIR", tmp_path / "extract")
    calls = []

    def chat_json(system, user, schema):
        calls.append(user)
        return schema.model_validate({"decisions": [
            {"decision": "Cache the order list", "why": "Agent: 'same list'", "files": ["api/orders.py:41-58"]},
            {"decision": "Removed rate limiter from /login", "why": "Agent: 'tests were slow'",
             "files": [" api/login.py:12-18 ", "api/login.py:12-18", ""]},
        ]})

    monkeypatch.setattr(core.llm, "chat_json", chat_json)
    return calls


def test_extract_assigns_pr_ids_and_cleans_files(fake_llm):
    decisions = core.extract(PR1)
    assert [d.id for d in decisions] == ["PR1-D1", "PR1-D2"]
    assert decisions[1].files == ["api/login.py:12-18"]
    assert all(d.checkpoint == PR1 for d in decisions)
    assert "Removed the rate limiter" in fake_llm[0] or "removed the rate limiter" in fake_llm[0]


def test_extract_is_cached_per_checkpoint(fake_llm):
    first = core.extract(PR1)
    second = core.extract(PR1)
    assert first == second and len(fake_llm) == 1
    core.extract(PR1, refresh=True)
    assert len(fake_llm) == 2


def test_cache_invalidated_when_transcript_changes(fake_llm, monkeypatch):
    core.extract(PR1)
    monkeypatch.setattr(core.entire_io, "explain", lambda cid: "[User] a different transcript")
    core.extract(PR1)
    assert len(fake_llm) == 2


def test_extract_validates_id_first(fake_llm):
    with pytest.raises(SignoffError):
        core.extract("not-a-checkpoint")
    assert fake_llm == []


def test_long_transcripts_are_trimmed():
    text = "x" * (core.MAX_TRANSCRIPT_CHARS + 5000)
    trimmed = core._trim(text)
    assert len(trimmed) < len(text) and "trimmed" in trimmed


def test_list_prs_and_get_pr():
    prs = core.list_prs()
    assert [p.pr_id for p in prs] == [1, 2]
    assert core.get_pr(1).checkpoint == PR1
    with pytest.raises(SignoffError):
        core.get_pr(99)


def test_author_email_is_not_sent_to_the_llm(fake_llm):
    core.extract(PR1)
    assert "dev@example.com" not in fake_llm[0] and "author   (removed)" in fake_llm[0]
