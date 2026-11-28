"""Do the picks beat the market? The monthly ranking test, its verdicts, and the buy list using a score that passed (no network)."""
from __future__ import annotations

import random

import numpy as np
import pandas as pd
import pytest

from app import final, picks, rating

MONTHS = [f"{y}-{m:02d}" for y in range(2018, 2024) for m in range(1, 13)]  # 72 months
NOW = pd.Timestamp("2026-11-28")


def universe(ret_of, adtv_of=lambda k: 5e6, scores_of=None, n=20, months=MONTHS, seed=1, order=None):
    """{symbol: month rows}: stock k earns ret_of(k) a month (plus a little noise) and carries the given scores."""
    rnd = random.Random(seed)
    scores_of = scores_of or (lambda k: {"rsi": float(k), "oversold": -float(k), "technical": 50.0})
    out = {}
    for k in (order or range(n)):
        close, rows = 100.0, {}
        for m in months:
            rows[m] = {"date": f"{m}-28", "close": close, "adtv": adtv_of(k), "scores": scores_of(k)}
            close *= 1 + ret_of(k) + rnd.gauss(0, 0.002)
        out[f"S{k:02d}.CA"] = rows
    return out


def by_key(res: dict) -> dict:
    return {s["key"]: s for s in res["scores"]}


def test_a_score_that_picks_winners_works_and_its_mirror_hurts():
    res = picks.evaluate(universe(lambda k: 0.005 + 0.002 * k), None, fee_pct=0.2, now=NOW)
    s = by_key(res)
    assert res["months"] == len(MONTHS) - 1 and res["stocksPerMonth"] == 20
    # top fifth = stocks 16-19 (avg 17.5) vs all (avg 9.5): 8 x 0.2% = 1.6% a month; held throughout, so almost no costs
    assert s["rsi"]["excessPct"] == pytest.approx(1.6, abs=0.1) and s["rsi"]["verdict"] == "works"
    assert s["rsi"]["turnoverPct"] == 0 and s["rsi"]["netPct"] <= s["rsi"]["excessPct"]   # only the first month's buy is paid for
    churn = universe(lambda k: 0.005 + 0.002 * k, scores_of=lambda k: {"rsi": random.random()}, seed=2)
    c = by_key(picks.evaluate(churn, None, fee_pct=0.5, now=NOW))["rsi"]   # a new top fifth most months: costs bite
    assert c["turnoverPct"] > 50 and c["netPct"] < c["excessPct"] - 0.3
    assert s["oversold"]["verdict"] == "hurts" and s["oversold"]["netPct"] < 0
    assert s["rsi"]["recent"]["months"] == 36 and set(s["rsi"]["byYear"]) == {str(y) for y in range(2018, 2024)}
    assert s["nearHigh"]["months"] == 0 and s["nearHigh"]["verdict"] == "few"   # no stock has that score


def test_ties_go_to_the_more_liquid_stock_on_the_day_not_to_list_order():
    # every stock has the same technical score; the most liquid ones (low k) are the losers. Listing the winners first
    # (as today's most-traded list would) must not pick them: that would be using the future.
    res = picks.evaluate(universe(lambda k: 0.005 + 0.002 * k, adtv_of=lambda k: 1e7 - k * 1e5, order=range(19, -1, -1)),
                         None, now=NOW)
    assert by_key(res)["technical"]["netPct"] < 0


def test_a_score_that_stopped_working_is_faded_not_works():
    early = MONTHS[:36]   # winners for 3 years, then mild losers for 3: positive over all history, negative lately
    ret = lambda k, m: 0.005 + (0.002 * k if m in early else -0.0005 * k)
    rnd, data = random.Random(3), {}
    for k in range(20):
        close, rows = 100.0, {}
        for m in MONTHS:
            rows[m] = {"date": f"{m}-28", "close": close, "adtv": 5e6, "scores": {"rsi": float(k)}}
            close *= 1 + ret(k, m) + rnd.gauss(0, 0.0005)
        data[f"S{k:02d}.CA"] = rows
    s = by_key(picks.evaluate(data, None, now=NOW))["rsi"]
    assert s["netPct"] > 0 and s["t"] >= picks.MIN_T and s["recent"]["netPct"] < 0 and s["verdict"] == "faded"


def test_noise_is_no_reliable_edge():
    rnd = random.Random(7)
    rets = {k: [rnd.gauss(0.01, 0.06) for _ in MONTHS] for k in range(30)}
    data = {}
    for k in range(30):
        close, rows = 100.0, {}
        for i, m in enumerate(MONTHS):
            rows[m] = {"date": f"{m}-28", "close": close, "adtv": 5e6, "scores": {"rsi": rnd.random() * 100}}
            close *= 1 + rets[k][i]
        data[f"S{k:02d}.CA"] = rows
    assert by_key(picks.evaluate(data, None, now=NOW))["rsi"]["verdict"] in ("unproven", "few")


def test_liquidity_floor_data_errors_suspensions_and_the_month_under_way():
    data = universe(lambda k: 0.01)
    data["S00.CA"]["2020-06"]["close"] = data["S00.CA"]["2020-05"]["close"] * 10    # a bad print: the moves in and out are dropped
    data["S01.CA"]["2020-06"]["date"] = "2020-06-02"                               # suspended for most of June: left out
    res = picks.evaluate(data, None, min_adtv=1e6, now=NOW)
    assert res["dropped"] == 2  # into June and out of it
    thin = universe(lambda k: 0.01, adtv_of=lambda k: 5e5 if k < 5 else 5e6, n=18)
    assert picks.evaluate(thin, None, min_adtv=1e6, now=NOW)["months"] == 0   # 13 liquid stocks: fewer than MIN_STOCKS
    # the month under way hasn't ended: it isn't an end point
    assert picks.evaluate(universe(lambda k: 0.01), None, now=pd.Timestamp("2023-12-15"))["to"] == "2023-11-28"


def test_benchmark_and_average_stock():
    bench = {m: {"date": f"{m}-28", "close": 100 * 1.01 ** i} for i, m in enumerate(MONTHS)}
    res = picks.evaluate(universe(lambda k: 0.02), bench, now=NOW)
    assert res["bench"]["pct"] == pytest.approx(1.0, abs=0.01) and res["avgStock"]["pct"] == pytest.approx(2.0, abs=0.1)


def test_month_rows_use_the_live_scorecard_on_the_trailing_year_only():
    n = 400
    idx = pd.bdate_range("2024-01-01", periods=n)
    close = pd.Series(100 * 1.002 ** np.arange(n), index=idx)
    df = pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": 1e5})
    rows = picks.month_rows(df)
    last = rows[idx[-1].strftime("%Y-%m")]
    assert last["date"] == idx[-1].strftime("%Y-%m-%d") and last["adtv"] == pytest.approx(close.iloc[-20:].mean() * 1e5)
    want = picks.scores_from(rating.technical_score(df.iloc[-picks.TECH_WINDOW:], "1d"))
    assert last["scores"] == want and set(want) == {"technical", "rsi", "oversold", "nearHigh", "momentum"}
    assert rows[idx[0].strftime("%Y-%m")]["scores"] == {}   # less than a year of bars before it: not scored
    assert "scores" not in picks.month_rows(df, scored=False)[idx[-1].strftime("%Y-%m")]


def test_scores_from_skips_missing_items():
    tech = {"pct": 70, "items": [{"key": "rsi", "status": "strong", "value": 66.0}, {"key": "nearHigh", "status": "na", "value": None}]}
    assert picks.scores_from(tech) == {"technical": 70.0, "rsi": 66.0, "oversold": -66.0}
    assert picks.scores_from(None) == {}


def test_ranker_only_when_a_score_works():
    assert picks.ranker() is None                       # never run
    res = {"universe": "egx_top", "generatedAt": "2026-11-28T00:00:00+00:00",
           "scores": [{"key": "rsi", "label": "RSI, highest first", "verdict": "unproven", "t": 1.8, "netPct": 0.5},
                      {"key": "nearHigh", "label": "Nearest its 52-week high", "verdict": "faded", "t": 2.4, "netPct": 0.6}]}
    picks.save(res)
    assert picks.ranker() is None
    res["scores"][0] |= {"verdict": "works", "t": 2.3}
    picks.save(res)
    assert picks.ranker()["key"] == "rsi"


def test_buy_list_orders_by_a_score_that_passed(monkeypatch):
    from app import screener
    from tests.test_final import fake_call, live
    tech = lambda rsi: {"pct": 60, "items": [{"key": "rsi", "status": "strong", "value": rsi}]}
    rows = [live(s) | {"adtv": a, "tech": tech(r)} for s, a, r in (("A.CA", 9e6, 55.0), ("B.CA", 1e6, 80.0), ("C.CA", 5e6, 65.0))]
    monkeypatch.setattr(screener, "scan", lambda syms, i, p: {"skipped": [], "results": rows})
    monkeypatch.setattr(final, "call_for", fake_call({"A.CA": ("buy", 1), "B.CA": ("buy", 1), "C.CA": ("buy", 1)}))
    out = final.buy_list(["A.CA"])
    assert out["rankedBy"] is None and [r["symbol"] for r in out["results"]] == ["A.CA", "C.CA", "B.CA"]   # the more liquid
    monkeypatch.setattr(picks, "ranker", lambda universe=picks.RANK_UNIVERSE: {"key": "rsi", "label": "RSI, highest first"})
    out = final.buy_list(["A.CA"])
    assert out["rankedBy"]["key"] == "rsi" and [r["symbol"] for r in out["results"]] == ["B.CA", "C.CA", "A.CA"]
    assert out["results"][0]["scores"]["rsi"] == 80.0


def test_endpoints(monkeypatch):
    from fastapi.testclient import TestClient

    from app import main
    monkeypatch.setattr(main, "get_universe", lambda u: {"symbols": ["A.CA"]} if u == "egx_top" else None)
    client = TestClient(main.app)
    b = client.get("/api/picks/backtest").json()
    assert b["result"] is None and b["status"] == {"running": False, "error": None} and b["rankedBy"] is None
    assert client.get("/api/picks/backtest?universe=nope").status_code == 400
