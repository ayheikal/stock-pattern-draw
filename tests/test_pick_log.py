"""Live record of the buy list: what gets logged, how it's scored against EGX 30, and the run after each session (no network)."""
from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from app import final, pick_log


def call(symbol: str, key: str = "buy", last_bar: str = "2026-10-01", last: float = 10.0, levels: dict | None = None) -> dict:
    lab, _, group = final.DECISIONS[key]
    return {"symbol": symbol, "name": f"{symbol} name", "decision": {"key": key, "label": lab, "group": group, "reason": ""},
            "lastBar": last_bar, "last": last, "levels": levels, "scores": {"rsi": 60.0}}


def buys(*calls, ranked=None) -> dict:
    return {"results": list(calls), "rankedBy": ranked}


def frame(closes, start: str = "2026-01-01") -> pd.DataFrame:
    c = pd.Series(np.asarray(closes, dtype=float), index=pd.bdate_range(start, periods=len(closes)))
    return pd.DataFrame({"Open": c, "High": c * 1.001, "Low": c * 0.999, "Close": c, "Volume": 1e5})


def test_record_logs_buy_calls_once_a_month():
    assert pick_log.record(buys(call("EGX:COMI"), call("EGX:TMGH", "wait")), "egx_top", "page") == 1   # a Wait isn't a pick
    assert pick_log.record(buys(call("COMI.CA", last_bar="2026-10-20")), "egx_top", "auto") == 0  # same stock (Yahoo code), within 30 days
    assert pick_log.record(buys(call("EGX:COMI", last_bar="2026-11-05")), "egx_top", "auto") == 1
    first, second = pick_log.load()["picks"]
    assert (first["call"], first["rank"], first["of"], first["date"], first["source"]) == ("buy", 1, 2, "2026-10-01", "page")
    assert first["scores"] == {"rsi": 60.0} and first["status"] == "open" and second["date"] == "2026-11-05"
    assert pick_log.record(buys(call("EGX:ETEL", last_bar=None)), "egx_top", "page") == 0   # no session date: can't be scored


def test_score_measures_from_that_session_close_against_egx30():
    stock = frame(np.linspace(10, 14, 100))
    bench = frame(np.linspace(1000, 1100, 100))
    c = stock["Close"]
    day = stock.index[10].strftime("%Y-%m-%d")
    pick_log.record(buys(call("EGX:COMI", last_bar=day, last=10.3,
                              levels={"entry": float(c.iloc[10]), "stop": 9.0, "target": float(c.iloc[10]) * 1.1})), "egx_top", "page")
    late = stock.index[90].strftime("%Y-%m-%d")
    pick_log.record(buys(call("EGX:ETEL", last_bar=late, levels={"entry": float(c.iloc[90]), "stop": 9.0, "target": 99.0})), "egx_top", "page")
    fetch = lambda s, i, p: (s, bench if s == "EGX30" else stock, {})
    assert pick_log.score(fetch) == 1
    done, open_ = pick_log.load()["picks"]
    want = (c.iloc[31] / c.iloc[10] - 1) * 100
    b = (bench["Close"].iloc[31] / bench["Close"].iloc[10] - 1) * 100
    r = done["results"]["1m"]
    assert r["date"] == stock.index[31].strftime("%Y-%m-%d") and r["retPct"] == pytest.approx(want, abs=0.01)
    assert r["benchPct"] == pytest.approx(b, abs=0.01) and r["excessPct"] == pytest.approx(want - b, abs=0.02)
    assert "3m" in done["results"] and done["plan"]["outcome"] == "target" and done["status"] == "done"
    # 9 bars after it: no horizon yet, and the plan's time isn't up, so no "neither" either
    assert open_["results"] == {} and "plan" not in open_ and open_["status"] == "open"

    rep = pick_log.report(0.2)
    h1 = rep["horizons"][0]
    assert (rep["total"], rep["open"], h1["n"]) == (2, 1, 1) and h1["netPct"] == pytest.approx(h1["excessPct"] - 0.4, abs=0.01)
    e = float(c.iloc[10])
    assert rep["plan"] == {"n": 1, "targetPct": 100, "stopPct": 0, "timeoutPct": 0, "avgR": pytest.approx(0.1 * e / (e - 9.0), abs=0.01)}
    assert [p["symbol"] for p in rep["picks"]] == ["EGX:ETEL", "EGX:COMI"]   # newest first


def test_after_each_closed_session_once(monkeypatch):
    built = []
    build = lambda u: built.append(u) or buys(call("EGX:COMI", last_bar="2026-11-26"))
    monkeypatch.setattr(pick_log, "score", lambda *a, **k: 0)
    pick_log.tick(build, datetime(2026, 11, 29, 12, 0))     # Sunday, in session: wait for the close
    assert built == []
    pick_log.tick(build, datetime(2026, 11, 26, 18, 0))     # Thursday evening
    st = pick_log.load()
    assert built == ["egx_top"] and st["lastAuto"] == "2026-11-26" and st["picks"][0]["source"] == "auto"
    pick_log.tick(build, datetime(2026, 11, 27, 9, 0))      # Friday: no new session since
    assert built == ["egx_top"]
    pick_log.set_auto(False)
    pick_log.tick(build, datetime(2026, 11, 29, 16, 0))     # switched off
    assert built == ["egx_top"]


def test_a_failed_run_is_retried_later_not_every_minute(monkeypatch):
    calls = []

    def broken(u):
        calls.append(u)
        raise OSError("offline")
    monkeypatch.setattr(pick_log, "score", lambda *a, **k: 0)
    pick_log.tick(broken, datetime(2026, 11, 26, 18, 0))
    pick_log.tick(broken, datetime(2026, 11, 26, 18, 1))
    st = pick_log.load()
    assert calls == ["egx_top"] and st["lastAuto"] is None and "offline" in st["lastError"]


def test_endpoints():
    from fastapi.testclient import TestClient

    from app import main
    client = TestClient(main.app)
    b = client.get("/api/picks/log").json()
    assert b["total"] == 0 and b["auto"]["on"] is True and b["snapshots"]["count"] == 0
    assert client.put("/api/picks/log/auto", json={"on": False}).json()["on"] is False
