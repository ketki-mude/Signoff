import json
import subprocess

import pytest

from signoff import core, snyk_io
from signoff.models import Decision, SignoffError

CP = "01K9Q3V7M2X8T4R6N0B5C1D2E3"


def dec(*files):
    return Decision(id="PR1-D9", decision="d", why="w", files=list(files), checkpoint=CP)


def test_parse_pr1_fixture():
    findings = snyk_io.findings_for_pr(1)
    assert [(f.path, f.start, f.severity) for f in findings] == [
        ("api/login.py", 14, "high"), ("api/export.py", 27, "low")]
    assert snyk_io.findings_for_pr(2) == []


def test_finding_maps_to_decision_line_range():
    findings = snyk_io.findings_for_pr(1)
    assert snyk_io.match(dec("api/login.py:12-18"), findings).severity == "high"
    assert snyk_io.match(dec("api/export.py:24-31"), findings).severity == "low"
    assert snyk_io.match(dec("api/export.py:60-84"), findings) is None   # same file, other lines
    assert snyk_io.match(dec("api/orders.py:41-58"), findings) is None   # other file
    assert snyk_io.match(dec("api/login.py"), findings).rule == "sample/AuthEndpointWithoutRateLimit"


def test_highest_severity_wins():
    findings = [snyk_io.Finding(path="a.py", start=5, end=5, severity="low", rule="r1"),
                snyk_io.Finding(path="a.py", start=6, end=6, severity="high", rule="r2")]
    assert snyk_io.match(dec("a.py:1-10"), findings).rule == "r2"


def test_check_attaches_snyk_from_the_prs_scan():
    d4 = Decision(id="PR1-D4", decision="Removed rate limiter", why="w", files=["api/login.py:12-18"], checkpoint=CP)
    [v] = core.check([d4], memory=False)
    assert v.verdict == "new" and v.snyk.severity == "high" and v.snyk.line == 14


def test_scan_code_uses_argument_list_and_timeout(monkeypatch, tmp_path):
    calls = []
    sarif = {"runs": [{"results": [{"ruleId": "python/X", "level": "warning",
                                    "locations": [{"physicalLocation": {"artifactLocation": {"uri": "a.py"},
                                                                         "region": {"startLine": 3}}}]}]}]}

    def run(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 1, stdout=json.dumps(sarif), stderr="")

    monkeypatch.setattr(snyk_io.shutil, "which", lambda n: "/usr/bin/snyk")
    monkeypatch.setattr(snyk_io.subprocess, "run", run)
    [f] = snyk_io.scan_code(tmp_path)
    assert (f.path, f.severity) == ("a.py", "medium")
    args, kw = calls[0]
    assert args[:4] == ["/usr/bin/snyk", "code", "test", "--json"] and kw["timeout"] == snyk_io.TIMEOUT_SECONDS
    assert kw.get("shell", False) is False


def test_scan_code_error_is_readable(monkeypatch, tmp_path):
    monkeypatch.setattr(snyk_io.shutil, "which", lambda n: "/usr/bin/snyk")
    monkeypatch.setattr(snyk_io.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 2, stdout=json.dumps({"ok": False, "error": "Snyk Code is not supported"}), stderr=""))
    with pytest.raises(SignoffError, match="not supported"):
        snyk_io.scan_code(tmp_path)
