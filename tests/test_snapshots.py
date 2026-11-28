"""Fundamentals saved after each session, and the session calendar they use (no network)."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from app import alerts, egx, snapshots


@pytest.fixture(autouse=True)
def _fresh_state():
    snapshots._state.update(lastTry=None, lastError=None)


def test_last_session():
    assert alerts.last_session(datetime(2026, 11, 26, 18, 0)) == date(2026, 11, 26)   # Thursday, after the close
    assert alerts.last_session(datetime(2026, 11, 26, 12, 0)) == date(2026, 11, 25)   # during Thursday's session
    assert alerts.last_session(datetime(2026, 11, 28, 12, 0)) == date(2026, 11, 26)   # Saturday
    assert alerts.last_session(datetime(2026, 11, 29, 9, 0)) == date(2026, 11, 26)    # Sunday, before the open
    assert alerts.last_session(datetime(2026, 11, 26, 18, 0), [date(2026, 11, 26)]) == date(2026, 11, 25)  # a holiday


def test_one_copy_after_each_session(monkeypatch):
    monkeypatch.setattr(egx, "fetch_fundamentals", lambda: {"asOf": 1, "stocks": [{"symbol": "COMI.CA", "pe": 5.0, "value": 1e8}]})
    assert snapshots.due(datetime(2026, 11, 26, 12, 0)) is None            # in session: wait for the close
    out = snapshots.tick(datetime(2026, 11, 26, 18, 0))
    assert out == {"session": "2026-11-26", "takenAt": "2026-11-26T18:00:00", "stocks": 1}
    saved = snapshots.load("2026-11-26")
    assert saved["stocks"][0]["pe"] == 5.0 and saved["takenAt"] == "2026-11-26T18:00:00"
    snapshots._state["lastTry"] = None
    assert snapshots.tick(datetime(2026, 11, 27, 10, 0)) is None          # Friday: Thursday is saved already
    st = snapshots.status()
    assert (st["count"], st["first"], st["last"], st["lastError"]) == (1, "2026-11-26", "2026-11-26", None)
    assert snapshots.days() == ["2026-11-26"]


def test_the_extra_backup_folder_gets_what_cant_be_rebuilt(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main, pick_log
    extra = tmp_path / "OneDrive" / "MarketLens"
    assert TestClient(main.app).put("/api/profile/settings", json={"backupDir": str(extra)}).status_code == 200
    monkeypatch.setattr(egx, "fetch_fundamentals", lambda: {"asOf": 1, "stocks": []})
    snapshots.take(date(2026, 11, 26))
    pick_log.set_auto(False)
    assert (extra / "snapshots" / "fundamentals-2026-11-26.json.gz").exists()
    assert pick_log.load()["auto"]["on"] is False and (extra / "pick_log.json").read_text(encoding="utf-8").count('"on": false') == 1


def test_a_failed_copy_waits_before_retrying():
    # the screener is offline in tests
    assert snapshots.tick(datetime(2026, 11, 26, 18, 0)) is None and "offline" in snapshots.status()["lastError"]
    assert snapshots.due(datetime(2026, 11, 26, 18, 5), last_try=snapshots._state["lastTry"]) is None
    assert snapshots.status()["count"] == 0
