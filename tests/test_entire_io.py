import json
import subprocess

import pytest

from signoff import entire_io
from signoff.models import SignoffError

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
