"""metrics(): review rows in Hotdata with a SQLite mirror. Hotdata is faked; no network."""

import json
import sqlite3
from datetime import date, timedelta
import pytest
import requests

from signoff import core, metrics
from signoff.models import Decision, Review, SignoffError, Verdict

PR1_CHECKPOINT = "01K9Q3V7M2X8T4R6N0B5C1D2E3"


def verdict(i, kind, checkpoint=PR1_CHECKPOINT):
    return Verdict(id=f"PR1-D{i}", decision=f"d{i}", why="w", files=[], checkpoint=checkpoint, verdict=kind)


PR1 = [verdict(1, "cleared"), verdict(2, "cleared"), verdict(3, "cleared"),
       verdict(4, "conflict"), verdict(5, "new"), verdict(6, "new")]


def review(pr_id=1, at="2026-12-15T22:00:00Z", **counts):
    values = {"decisions": 6, "cleared": 3, "conflict": 1, "new": 2, "human_seconds": 360} | counts
    return Review(pr_id=pr_id, at=at, **values)


def test_review_row_counts_and_estimates_human_time():
    row = metrics.review_row(1, PR1)
    assert (row.decisions, row.cleared, row.conflict, row.new) == (6, 3, 1, 2)
    assert row.human_seconds == 3 * metrics.HUMAN_SECONDS_PER_DECISION  # conflict + new need a human
    assert metrics.review_row(1, PR1, human_seconds=42).human_seconds == 42


def test_auto_cleared_pct_is_cleared_over_all_decisions():
    m = metrics.compute([review(), review(pr_id=2, decisions=4, cleared=4, conflict=0, new=0)])
    assert m.auto_cleared_pct == 70.0  # 7 of 10
    assert metrics.compute([]).auto_cleared_pct == 0.0


def test_without_hotdata_reviews_go_to_sqlite():
    assert metrics.record(review()) == "sqlite"
    m, source = metrics.load()
    assert source.startswith("sqlite") and [r.pr_id for r in m.reviews] == [1]


def test_rerun_with_same_counts_is_skipped_but_a_changed_review_is_logged():
    metrics.record(review(at="2026-12-15T22:00:00Z"))
    assert metrics.record(review(at="2026-12-15T22:03:00Z")) == "skipped"
    assert metrics.record(review(at="2026-12-15T22:04:00Z", cleared=5, new=0)) == "sqlite"
    assert metrics.record(review(at="2026-12-15T22:30:00Z", cleared=5, new=0)) == "sqlite"
    assert len(metrics.load()[0].reviews) == 3


class FakeHotdata:
    """Answers the Hotdata REST calls metrics makes; can be switched off to simulate an outage."""

    def __init__(self):
        self.up, self.rows, self.calls = True, [], []

    def __call__(self, method, url, headers=None, timeout=None, **kwargs):
        assert url.startswith("https://api.hotdata.dev/v1/") and timeout
        self.calls.append((method, url.removeprefix(metrics.HOTDATA_URL), headers, kwargs))
        if not self.up:
            raise requests.ConnectionError("down")
        path = url.removeprefix(metrics.HOTDATA_URL)
        if path == "/workspaces":
            return self.reply({"workspaces": [{"public_id": "ws1", "active": True}]})
        assert headers["X-Workspace-Id"] == "ws1" and headers["Authorization"] == "Bearer test-key"
        if path == "/databases/by-name":
            return self.reply({"id": "db1"})
        if path.endswith("/loads"):
            body = kwargs["json"]
            assert body["mode"] == "append" and body["format"] == "csv"
            header, *lines = body["data"].strip().split("\n")
            assert header == ",".join(metrics.COLUMNS)
            self.rows += [line.split(",") for line in lines]
            return self.reply({"row_count": len(self.rows)})
        if path == "/query":
            assert kwargs["json"]["database_id"] == "db1"
            rows = [[int(r[0]), r[1], *map(int, r[2:])] for r in self.rows]
            if "date_trunc('week'" in kwargs["json"]["sql"]:  # the weekly trend, aggregated in Hotdata
                weeks = {}
                for r in rows:
                    day = date.fromisoformat(r[1][:10])
                    week = weeks.setdefault((day - timedelta(days=day.weekday())).isoformat() + "T00:00:00",
                                            [0, 0, 0, 0, 0])
                    for i, v in enumerate((1, r[2], r[3], r[6], r[7])):
                        week[i] += v
                return self.reply({"columns": list(metrics.WEEK_COLUMNS),
                                   "rows": [[k, *v] for k, v in sorted(weeks.items())]})
            return self.reply({"columns": list(metrics.COLUMNS), "rows": rows})
        raise AssertionError(path)

    @staticmethod
    def reply(data, status=200):
        resp = requests.Response()
        resp.status_code, resp._content = status, json.dumps(data).encode()
        return resp


def use_hotdata(monkeypatch):
    fake = FakeHotdata()
    monkeypatch.setenv("HOTDATA_API_KEY", "test-key")
    monkeypatch.delenv("HOTDATA_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(metrics, "hotdata_enabled", lambda: True)
    monkeypatch.setattr(metrics.requests, "request", fake)
    return fake


def test_reviews_are_appended_to_hotdata_and_read_back(monkeypatch):
    fake = use_hotdata(monkeypatch)
    assert metrics.record(review()) == "hotdata"
    m, source = metrics.load()
    assert source == "hotdata" and m.reviews == [review()]
    assert [(w.week, w.reviews, w.auto_cleared_pct) for w in m.weekly] == [("2026-12-14", 1, 50.0)]


def test_hotdata_outage_falls_back_to_sqlite_and_syncs_later(monkeypatch):
    fake = use_hotdata(monkeypatch)
    fake.up = False
    assert metrics.record(review(pr_id=1)) == "sqlite"
    m, source = metrics.load()
    assert source.startswith("sqlite (Hotdata unreachable") and len(m.reviews) == 1

    fake.up = True
    assert metrics.record(review(pr_id=2, at="2026-12-15T22:05:00Z")) == "hotdata"
    assert [row[0] for row in fake.rows] == ["1", "2"]  # the missed row was pushed too
    assert metrics.record(review(pr_id=3, at="2026-12-15T22:06:00Z")) == "hotdata"
    assert [row[0] for row in fake.rows] == ["1", "2", "3"]  # and only once


def test_memory_on_check_logs_one_review_and_internal_rechecks_do_not(monkeypatch):
    monkeypatch.setattr(core, "_verdicts", lambda ds, memory=True: PR1 if memory else [])
    decisions = [Decision(**v.model_dump()) for v in PR1]
    core.check(decisions)
    core.check(decisions, memory=False)
    core._verdicts(decisions)  # what sign_off / audit / graph use
    m = core.metrics()
    assert [(r.pr_id, r.cleared, r.new) for r in m.reviews] == [(1, 3, 2)]
    assert m.auto_cleared_pct == 50.0


def test_metrics_failure_never_breaks_a_review(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "_verdicts", lambda ds, memory=True: PR1)
    (tmp_path / "a_file").write_text("x")
    monkeypatch.setattr(metrics, "DB_PATH", tmp_path / "a_file" / "metrics.sqlite3")  # cannot be created
    assert core.check([Decision(**v.model_dump()) for v in PR1]) == PR1


def test_metrics_are_never_read_when_judging(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("verdicts must not read metrics")
    monkeypatch.setattr(metrics, "load", boom)
    monkeypatch.setattr(core.team_memory, "recall_many", lambda qs, top_k: [[] for _ in qs])
    monkeypatch.setattr(core, "precedents", lambda: [])
    monkeypatch.setattr(core.llm, "chat_json", lambda s, u, schema: schema(reason="r", verdict="new", evidence_ids=[]))
    [v] = core._verdicts([Decision(**PR1[4].model_dump())])
    assert v.verdict == "new"


def test_weekly_trend_groups_by_monday_in_sqlite():
    metrics.record(review(pr_id=1, at="2026-12-14T10:00:00Z"))   # Monday
    metrics.record(review(pr_id=2, at="2026-12-20T10:00:00Z", cleared=6, conflict=0, new=0))  # Sunday
    metrics.record(review(pr_id=3, at="2026-12-21T10:00:00Z", decisions=4, cleared=1, conflict=0, new=3))
    weekly = metrics.load()[0].weekly
    assert [(w.week, w.reviews, w.decisions, w.cleared, w.auto_cleared_pct) for w in weekly] == [
        ("2026-12-14", 2, 12, 9, 75.0), ("2026-12-21", 1, 4, 1, 25.0)]


def test_sample_history_is_flagged_and_loads_once(monkeypatch):
    count, store = metrics.load_sample()
    assert count == 24 and store == "sqlite"
    metrics.record(review(pr_id=1, at="2026-12-15T22:00:00Z"))
    m = metrics.load()[0]
    assert sum(r.sample for r in m.reviews) == 24 and not m.reviews[-1].sample
    assert len(m.weekly) == 7 and m.weekly[0].sample_reviews == 4 and m.weekly[-1].sample_reviews == 0
    assert m.weekly[0].auto_cleared_pct < m.weekly[5].auto_cleared_pct  # precedent builds up
    with pytest.raises(SignoffError, match="already loaded"):
        metrics.load_sample()


def test_sample_flag_reaches_hotdata(monkeypatch):
    fake = use_hotdata(monkeypatch)
    assert metrics.load_sample()[1] == "hotdata"
    assert len(fake.rows) == 24 and all(row[-1] == "1" for row in fake.rows)
    m, source = metrics.load()
    assert source == "hotdata" and all(r.sample for r in m.reviews) and len(m.weekly) == 6


def test_old_local_mirror_gains_the_sample_column():
    metrics.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(metrics.DB_PATH) as conn:
        conn.execute("CREATE TABLE reviews (pr_id INTEGER, at TEXT, decisions INTEGER, cleared INTEGER, "
                     "conflict INTEGER, new INTEGER, human_seconds INTEGER, synced INTEGER DEFAULT 0)")
        conn.execute("INSERT INTO reviews VALUES (1, '2026-12-15T22:00:00Z', 6, 5, 1, 0, 120, 1)")
    [r] = metrics.load()[0].reviews
    assert r.cleared == 5 and r.sample is False
