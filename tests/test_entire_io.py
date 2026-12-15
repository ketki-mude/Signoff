import json
import subprocess

import pytest

from signoff import entire_io
from signoff.models import SignoffError

_REAL_SEARCH = entire_io.search  # captured before the autouse fixture replaces it
REAL_ID = "01M9XSP9FA01X1G9Q3HTFSBWWD"  # not in data/prs.json, so it goes to the CLI


@pytest.fixture
def fake_cli(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append({"args": args, **kwargs})
        return subprocess.CompletedProcess(args, 0, stdout="● Checkpoint ...\n[User] hi\n", stderr="")

    monkeypatch.setattr(entire_io.shutil, "which", lambda name: "/usr/bin/entire")
    monkeypatch.setattr(entire_io.subprocess, "run", run)
    return calls


def test_cli_is_called_with_argument_list_timeout_and_no_shell(fake_cli):
    assert entire_io.explain(REAL_ID).startswith("● Checkpoint")
    call = fake_cli[0]
    assert call["args"] == ["/usr/bin/entire", "checkpoint", "explain", "--checkpoint", REAL_ID,
                            "--full", "--no-pager"]
    assert call.get("shell", False) is False
    assert call["timeout"] == entire_io.TIMEOUT_SECONDS


@pytest.mark.parametrize("bad", ["--full", "01M9; rm -rf /", "../../etc/passwd", ""])
def test_invalid_id_never_reaches_the_cli(fake_cli, bad):
    with pytest.raises(SignoffError):
        entire_io.explain(bad)
    assert fake_cli == []


def test_fixture_used_for_demo_prs(fake_cli):
    pr1 = next(e for e in entire_io.pr_entries() if e["pr_id"] == 1)
    text = entire_io.explain(pr1["checkpoint"])
    assert "Removed the rate limiter" in text or "removed the rate limiter" in text
    assert fake_cli == []


def test_timeout_is_readable(monkeypatch):
    def run(args, **kwargs):
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(entire_io.shutil, "which", lambda name: "/usr/bin/entire")
    monkeypatch.setattr(entire_io.subprocess, "run", run)
    with pytest.raises(SignoffError, match="did not answer"):
        entire_io.explain(REAL_ID)


def test_cli_failure_is_readable(monkeypatch):
    monkeypatch.setattr(entire_io.shutil, "which", lambda name: "/usr/bin/entire")
    monkeypatch.setattr(entire_io.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 1, stdout="", stderr="checkpoint not found\nmore detail"))
    with pytest.raises(SignoffError, match="checkpoint not found"):
        entire_io.explain(REAL_ID)


def test_missing_cli(monkeypatch):
    monkeypatch.setattr(entire_io.shutil, "which", lambda name: None)
    with pytest.raises(SignoffError, match="not installed"):
        entire_io.explain(REAL_ID)


def test_fixture_path_traversal_rejected(tmp_path, monkeypatch):
    (tmp_path / "prs.json").write_text(json.dumps([
        {"pr_id": 9, "title": "x", "lines_changed": 1, "checkpoint": REAL_ID, "fixture": "../../.env"}]))
    monkeypatch.setattr(entire_io, "DATA_DIR", tmp_path)
    with pytest.raises(SignoffError, match="not allowed"):
        entire_io.explain(REAL_ID)



# --- Entire search and why --------------------------------------------------------

CP = "01M9XX43SSQ739476V48656JWB"
SHA = "5c0623524994f7c80c443a2878ae57954d11f8d0"


def test_search_maps_checkpoints_and_commits(monkeypatch):
    import signoff.entire_io as eio
    calls = []

    def run(args):
        calls.append(args)
        return json.dumps({"results": [
            {"type": "checkpoint", "id": CP, "title": "# Signoff"},
            {"type": "commit", "id": SHA, "title": "M4"},
            {"type": "checkpoint", "id": "not-an-id"},
        ]})

    def git(args):
        if args[:3] == ["log", "-1", "--format=%(trailers:key=Entire-Checkpoint,valueonly)"]:
            return CP
        return "5c06235 M4: sign_off() saves human approvals to Cognee as precedents"

    monkeypatch.setattr(eio, "_run_entire", run)
    monkeypatch.setattr(eio, "_git", git)
    hits = _REAL_SEARCH("how does a  precedent\nclear a decision")
    assert hits == [{"checkpoint": CP, "commit": "5c06235",
                     "title": "M4: sign_off() saves human approvals to Cognee as precedents"}]
    assert calls[0][-2:] == ["--", "how does a precedent clear a decision"]  # query can never become a flag


def test_search_is_best_effort(monkeypatch):
    import signoff.entire_io as eio

    def fail(args):
        raise SignoffError("Entire failed: not logged in")
    monkeypatch.setattr(eio, "_run_entire", fail)
    assert _REAL_SEARCH("anything") == []


def test_why_returns_no_prompt_and_validates_target(monkeypatch):
    import signoff.entire_io as eio
    monkeypatch.setattr(eio, "_run_entire", lambda args: json.dumps({"line": {
        "line_number": 20, "status": "checkpoint", "short_commit_sha": "5c062352", "checkpoint_id": CP,
        "agent": "Claude Code", "model": "m", "content": "A precedent approves a pattern",
        "prompt": "raw session text that may hold anything"}}))
    info = eio.why("signoff/verdicts.py:20")
    assert info["checkpoint_id"] == CP and "prompt" not in info and info["file"] == "signoff/verdicts.py"
    for bad in ("../etc/passwd:1", "/etc/passwd:1", "signoff/verdicts.py", "nope.py:3", "signoff/verdicts.py:0"):
        with pytest.raises(SignoffError):
            eio.why(bad)
