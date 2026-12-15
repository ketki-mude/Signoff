"""Snyk findings mapped onto decisions.

Findings come from `snyk code test --json` (SARIF) run on the code, or from a SARIF fixture that
data/prs.json names for a demo PR ("snyk" field). A finding belongs to a decision when it is in one of
the decision's files and inside its line range. The highest severity wins. A high or critical finding
means the decision can never be "cleared" (enforced in verdicts.apply_rules).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel

from signoff import entire_io
from signoff.config import DATA_DIR, REPO_ROOT
from signoff.models import Decision, SignoffError, SnykFinding

FIXTURES_DIR = DATA_DIR / "fixtures"
TIMEOUT_SECONDS = 300
LEVEL_TO_SEVERITY = {"error": "high", "warning": "medium", "note": "low", "none": "low"}
SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
_FIXTURE_NAME = re.compile(r"[A-Za-z0-9_.-]+\.json")
_FILE_SPEC = re.compile(r"^(?P<path>[^:]+?)(?::(?P<start>\d+)(?:-(?P<end>\d+))?)?$")


class Finding(BaseModel):
    path: str
    start: int
    end: int
    severity: str
    rule: str
    message: str = ""


def parse_sarif(data: dict) -> list[Finding]:
    """Findings from Snyk Code SARIF output."""
    findings: list[Finding] = []
    for run in data.get("runs", []) if isinstance(data, dict) else []:
        for result in run.get("results", []):
            level = str(result.get("level", "warning")).lower()
            for location in result.get("locations", [])[:1]:
                physical = location.get("physicalLocation", {})
                region = physical.get("region", {})
                path = str(physical.get("artifactLocation", {}).get("uri", "")).removeprefix("./")
                start = int(region.get("startLine", 0) or 0)
                if not path or not start:
                    continue
                findings.append(Finding(
                    path=path, start=start, end=int(region.get("endLine", start) or start),
                    severity=LEVEL_TO_SEVERITY.get(level, "medium"), rule=str(result.get("ruleId", "unknown")),
                    message=str(result.get("message", {}).get("text", ""))[:300]))
    return findings


def _fixture_for_pr(pr_id: int) -> Path | None:
    for entry in entire_io.pr_entries():
        if entry.get("pr_id") == pr_id and entry.get("snyk"):
            name = str(entry["snyk"])
            path = (FIXTURES_DIR / name).resolve()
            if not _FIXTURE_NAME.fullmatch(name) or path.parent != FIXTURES_DIR.resolve() or not path.is_file():
                raise SignoffError(f"Snyk fixture '{name}' in data/prs.json is missing or not allowed.")
            return path
    return None


def findings_for_pr(pr_id: int) -> list[Finding]:
    """Snyk findings for a PR's code. Demo PRs use their SARIF fixture; others have none on file."""
    fixture = _fixture_for_pr(pr_id)
    if not fixture:
        return []
    try:
        return parse_sarif(json.loads(fixture.read_text(encoding="utf-8")))
    except ValueError as exc:
        raise SignoffError(f"Snyk fixture {fixture.name} is not valid JSON.") from exc


def scan_code(path: Path = REPO_ROOT) -> list[Finding]:
    """Run `snyk code test --json` on a local checkout (argument list, timeout, no shell)."""
    exe = shutil.which("snyk")
    if not exe:
        raise SignoffError("The Snyk CLI is not installed or not on PATH.")
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [exe, "code", "test", "--json", str(Path(path).resolve())],
            capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        raise SignoffError(f"Snyk did not finish within {TIMEOUT_SECONDS} seconds.") from exc
    except OSError as exc:
        raise SignoffError(f"Could not run the Snyk CLI ({type(exc).__name__}).") from exc
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError as exc:
        raise SignoffError("Snyk returned output that is not JSON.") from exc
    if proc.returncode not in (0, 1):  # 0: no issues, 1: issues found
        raise SignoffError(f"Snyk Code scan failed: {str(data.get('error', 'unknown error'))[:200]}")
    return parse_sarif(data)


def _spec(file_spec: str) -> tuple[str, int | None, int | None]:
    match = _FILE_SPEC.match(file_spec.strip())
    if not match:
        return file_spec.strip(), None, None
    start = int(match["start"]) if match["start"] else None
    end = int(match["end"]) if match["end"] else start
    return match["path"].removeprefix("./"), start, end


def match(decision: Decision, findings: list[Finding]) -> SnykFinding | None:
    """The most severe finding inside the decision's files and line ranges, if any."""
    best: Finding | None = None
    for file_spec in decision.files:
        path, start, end = _spec(file_spec)
        for f in findings:
            same_file = f.path == path or f.path.endswith("/" + path) or path.endswith("/" + f.path)
            in_range = start is None or (f.start <= end and f.end >= start)
            if same_file and in_range and (
                    best is None or SEVERITY_RANK.get(f.severity, 0) > SEVERITY_RANK.get(best.severity, 0)):
                best = f
    return SnykFinding(severity=best.severity, rule=best.rule, line=best.start) if best else None
