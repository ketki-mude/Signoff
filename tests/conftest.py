import pytest

from signoff import entire_io, metrics


@pytest.fixture(autouse=True)
def isolated_metrics(tmp_path, monkeypatch):
    """Tests never write the real metrics mirror or call Hotdata."""
    monkeypatch.setattr(metrics, "DB_PATH", tmp_path / "metrics.sqlite3")
    monkeypatch.setattr(metrics, "hotdata_enabled", lambda: False)
    monkeypatch.setattr(metrics, "_ids", {})
    monkeypatch.setattr(entire_io, "search", lambda query, limit=3: [])  # no Entire search service in tests
