"""Review metrics: numbers only, stored in Hotdata with a local SQLite mirror.

Each memory-on review logs one row (PR, time, verdict counts, human seconds). Hotdata is the store
when HOTDATA_API_KEY is set; SQLite (.cache/metrics.sqlite3) mirrors every row and is the fallback
when Hotdata is not configured or unreachable. Rows Hotdata missed are pushed on the next write.
The weekly trend is aggregated by the store itself (Hotdata SQL, or SQLite when offline).
Synthetic history (data/sample_reviews.csv) can be loaded for demos; those rows carry sample=1.

These numbers are never read when deciding verdicts: verdicts come only from live Cognee recall.
"""

from __future__ import annotations

import csv
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import requests

from signoff.config import CACHE_DIR, DATA_DIR, setup_env
from signoff.models import Metrics, Review, SignoffError, Verdict, Week

DB_PATH = CACHE_DIR / "metrics.sqlite3"
SAMPLE_PATH = DATA_DIR / "sample_reviews.csv"
HOTDATA_URL = "https://api.hotdata.dev/v1"
HOTDATA_DATABASE = "signoff"
HOTDATA_SCHEMA = "public"
HOTDATA_TABLE = "reviews"
TIMEOUT = (10, 60)

# Estimate when the caller has no measured time: a human reads every decision that is not cleared.
HUMAN_SECONDS_PER_DECISION = 120
DUPLICATE_WINDOW = timedelta(minutes=10)

COLUMNS = ("pr_id", "at", "decisions", "cleared", "conflict", "new", "human_seconds", "sample")
COLUMN_TYPES = {"pr_id": "BIGINT", "at": "VARCHAR", "decisions": "BIGINT", "cleared": "BIGINT",
                "conflict": "BIGINT", "new": "BIGINT", "human_seconds": "BIGINT", "sample": "BIGINT"}
WEEK_COLUMNS = ("week", "reviews", "decisions", "cleared", "human_seconds", "sample_reviews")


class HotdataError(Exception):
    pass


# --- review rows ----------------------------------------------------------------

def review_row(pr_id: int, results: list[Verdict], human_seconds: int | None = None) -> Review:
    counts = {k: sum(1 for v in results if v.verdict == k) for k in ("cleared", "conflict", "new")}
    if human_seconds is None:
        human_seconds = (counts["conflict"] + counts["new"]) * HUMAN_SECONDS_PER_DECISION
    at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return Review(pr_id=pr_id, at=at, decisions=len(results), human_seconds=int(human_seconds), **counts)


def _pct(cleared: int, total: int) -> float:
    return round(100.0 * cleared / total, 1) if total else 0.0


def compute(reviews: list[Review], weekly: list[Week] | None = None) -> Metrics:
    total = sum(r.decisions for r in reviews)
    cleared = sum(r.cleared for r in reviews)
    return Metrics(reviews=sorted(reviews, key=lambda r: r.at), auto_cleared_pct=_pct(cleared, total),
                   weekly=weekly or [])


def _to_week(row) -> Week:
    values = dict(zip(WEEK_COLUMNS, row))
    values["week"] = str(values["week"])[:10]
    values = {k: (v if k == "week" else int(v or 0)) for k, v in values.items()}
    return Week(**values, auto_cleared_pct=_pct(values["cleared"], values["decisions"]))


# --- SQLite mirror ----------------------------------------------------------------

def _db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS reviews (pr_id INTEGER, at TEXT, decisions INTEGER, cleared INTEGER, "
        "conflict INTEGER, new INTEGER, human_seconds INTEGER, synced INTEGER DEFAULT 0, sample INTEGER DEFAULT 0)")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(reviews)")}
    if "sample" not in columns:  # mirror created before sample rows existed
        conn.execute("ALTER TABLE reviews ADD COLUMN sample INTEGER DEFAULT 0")
    return conn


_FIELDS = "pr_id, at, decisions, cleared, conflict, new, human_seconds, COALESCE(sample, 0) AS sample"
_SELECT_ALL = "SELECT " + _FIELDS + " FROM reviews ORDER BY at"
_SELECT_PR = "SELECT " + _FIELDS + " FROM reviews WHERE pr_id = ? ORDER BY at"
_SELECT_PENDING = "SELECT " + _FIELDS + " FROM reviews WHERE synced = 0 ORDER BY at"
_HAS_SAMPLE = "SELECT COUNT(*) FROM reviews WHERE sample = 1"
_INSERT = ("INSERT INTO reviews (pr_id, at, decisions, cleared, conflict, new, human_seconds, sample, synced) "
           "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)")
_HOTDATA_SELECT = _SELECT_ALL
_WEEK_SUMS = ("COUNT(*) AS reviews, SUM(decisions) AS decisions, SUM(cleared) AS cleared, "
              "SUM(human_seconds) AS human_seconds, SUM(COALESCE(sample, 0)) AS sample_reviews FROM reviews")
# Weeks start on Monday in both stores.
_HOTDATA_WEEKLY = ("SELECT CAST(date_trunc('week', CAST(substr(at, 1, 10) AS DATE)) AS VARCHAR) AS week, "
                   + _WEEK_SUMS + " GROUP BY 1 ORDER BY 1")
_SQLITE_WEEKLY = ("SELECT date(substr(at, 1, 10), 'weekday 0', '-6 days') AS week, "
                  + _WEEK_SUMS + " GROUP BY week ORDER BY week")


def _local_rows(query: str = _SELECT_ALL, args: tuple = ()) -> list[tuple]:
    with _db() as conn:
        return conn.execute(query, args).fetchall()


def _to_review(row) -> Review:
    values = dict(zip(COLUMNS, row))
    values["sample"] = bool(values.get("sample") or 0)
    return Review(**values)


def _row(review: Review) -> tuple:
    return tuple(int(getattr(review, c)) if c == "sample" else getattr(review, c) for c in COLUMNS)


def _is_duplicate(review: Review) -> bool:
    """Same PR, same counts, logged moments ago: a UI rerun, not a new review."""
    rows = _local_rows(_SELECT_PR, (review.pr_id,))
    if not rows:
        return False
    last = _to_review(rows[-1])
    same = (last.decisions, last.cleared, last.conflict, last.new) == (
        review.decisions, review.cleared, review.conflict, review.new)
    age = _parse_at(review.at) - _parse_at(last.at)
    return same and age < DUPLICATE_WINDOW


def _parse_at(at: str) -> datetime:
    return datetime.fromisoformat(at.replace("Z", "+00:00"))


# --- Hotdata REST -------------------------------------------------------------------

def hotdata_enabled() -> bool:
    setup_env()
    return bool(os.environ.get("HOTDATA_API_KEY"))


_ids: dict[str, str] = {}


def _headers(workspace: bool = True) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {os.environ['HOTDATA_API_KEY']}"}
    if workspace:
        headers["X-Workspace-Id"] = _workspace_id()
    return headers


def _call(method: str, path: str, workspace: bool = True, **kwargs) -> requests.Response:
    try:
        resp = requests.request(method, f"{HOTDATA_URL}{path}", headers=_headers(workspace),
                                timeout=TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        raise HotdataError(f"Hotdata unreachable ({type(exc).__name__})") from None
    return resp


def _check(resp: requests.Response, what: str) -> dict:
    if resp.status_code >= 400:
        try:
            message = resp.json().get("error", {}).get("message", "")
        except ValueError:
            message = ""
        raise HotdataError(f"Hotdata {what} failed: HTTP {resp.status_code} {message}".strip())
    return resp.json() if resp.content else {}


def _workspace_id() -> str:
    if "workspace" not in _ids:
        configured = os.environ.get("HOTDATA_WORKSPACE_ID")
        if configured:
            _ids["workspace"] = configured
        else:
            data = _check(_call("GET", "/workspaces", workspace=False), "workspace lookup")
            active = [w for w in data.get("workspaces", []) if w.get("active")] or data.get("workspaces", [])
            if not active:
                raise HotdataError("Hotdata has no workspace for this API key")
            _ids["workspace"] = active[0]["public_id"]
    return _ids["workspace"]


def _database_id(create: bool) -> str | None:
    if "database" not in _ids:
        resp = _call("GET", "/databases/by-name", params={"name": HOTDATA_DATABASE})
        if resp.status_code == 404:
            if not create:
                return None
            resp = _call("POST", "/databases", json={"name": HOTDATA_DATABASE,
                                                     "schemas": [{"name": HOTDATA_SCHEMA}]})
        _ids["database"] = _check(resp, "database lookup")["id"]
    return _ids["database"]


def _hotdata_append(reviews: list[Review]) -> None:
    db = _database_id(create=True)
    lines = [",".join(COLUMNS)] + [",".join(str(v) for v in _row(r)) for r in reviews]
    body = {"mode": "append", "format": "csv", "data": "\n".join(lines) + "\n", "columns": COLUMN_TYPES}
    path = f"/databases/{db}/schemas/{HOTDATA_SCHEMA}/tables/{HOTDATA_TABLE}/loads"
    _check(_call("POST", path, json=body), "load")


def _hotdata_query(sql: str) -> list[list]:
    db = _database_id(create=False)
    if db is None:
        return []
    data = _check(_call("POST", "/query", json={"database_id": db, "sql": sql, "async": False}), "query")
    return data.get("rows", [])


def _hotdata_metrics() -> Metrics:
    reviews = [_to_review(row) for row in _hotdata_query(_HOTDATA_SELECT)]
    weekly = [_to_week(row) for row in _hotdata_query(_HOTDATA_WEEKLY)] if reviews else []
    return compute(reviews, weekly)


def _local_metrics() -> Metrics:
    return compute([_to_review(r) for r in _local_rows()], [_to_week(r) for r in _local_rows(_SQLITE_WEEKLY)])


# --- public ---------------------------------------------------------------------

def _sync() -> str:
    """Push rows Hotdata has not seen yet. Returns the store that holds them."""
    if not hotdata_enabled():
        return "sqlite"
    pending = _local_rows(_SELECT_PENDING)
    try:
        _hotdata_append([_to_review(r) for r in pending])
    except HotdataError:
        return "sqlite"
    with _db() as conn:
        conn.execute("UPDATE reviews SET synced = 1 WHERE synced = 0")
    return "hotdata"


def record(review: Review) -> str:
    """Log one review. Returns where it went: "hotdata", "sqlite" or "skipped" (a rerun)."""
    try:
        if _is_duplicate(review):
            return "skipped"
        with _db() as conn:
            conn.execute(_INSERT, _row(review))
    except (sqlite3.Error, OSError) as exc:
        raise SignoffError(f"Could not save review metrics locally ({exc}).") from None
    return _sync()


def load_sample(path=None) -> tuple[int, str]:
    """Load the synthetic review history (sample=1) for demos. Returns (rows, store)."""
    path = path or SAMPLE_PATH
    try:
        with open(path, newline="") as f:
            reviews = [Review(**row, sample=True) for row in csv.DictReader(f)]
    except (OSError, ValueError) as exc:
        raise SignoffError(f"Could not read sample reviews ({exc}).") from None
    try:
        with _db() as conn:
            if conn.execute(_HAS_SAMPLE).fetchone()[0]:
                raise SignoffError("Sample reviews are already loaded. Run 'metrics --reset' first.")
            conn.executemany(_INSERT, [_row(r) for r in reviews])
    except (sqlite3.Error, OSError) as exc:
        raise SignoffError(f"Could not save sample reviews locally ({exc}).") from None
    return len(reviews), _sync()


def load() -> tuple[Metrics, str]:
    """Metrics plus the store they came from: Hotdata when reachable, else the SQLite mirror."""
    if hotdata_enabled():
        try:
            return _hotdata_metrics(), "hotdata"
        except HotdataError as exc:
            source = f"sqlite ({exc})"
    else:
        source = "sqlite (HOTDATA_API_KEY not set)"
    try:
        return _local_metrics(), source
    except (sqlite3.Error, OSError) as exc:
        raise SignoffError(f"Could not read review metrics ({exc}).") from None


def reset() -> None:
    """Demo reset: drop the local mirror and the Hotdata database."""
    DB_PATH.unlink(missing_ok=True)
    if not hotdata_enabled():
        return
    try:
        db = _database_id(create=False)
        if db:
            _check(_call("DELETE", f"/databases/{db}"), "delete")
    except HotdataError as exc:
        raise SignoffError(f"Local metrics cleared, but {exc}.") from None
    finally:
        _ids.pop("database", None)
