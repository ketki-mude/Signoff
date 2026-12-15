import pytest

from signoff import metrics


@pytest.fixture(autouse=True)
def isolated_metrics(tmp_path, monkeypatch):
    """Tests never write the real metrics mirror or call Hotdata."""
    monkeypatch.setattr(metrics, "DB_PATH", tmp_path / "metrics.sqlite3")
    monkeypatch.setattr(metrics, "hotdata_enabled", lambda: False)
    monkeypatch.setattr(metrics, "_ids", {})
