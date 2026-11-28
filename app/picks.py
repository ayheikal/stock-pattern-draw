"""Do the picks beat the market? Rank a watchlist by a score each month, hold the top fifth for a month, and compare it
with owning every stock equally and with EGX 30, after costs.

The Track record's other tables ask whether a signal on one stock beat that stock's normal week. A buy list has to
answer a different question: did the stocks it ranked first do better than simply owning all of them?

At each month's last session, every stock that traded at least the liquidity floor (20-session average) gets each
score from the bars up to that day only, through the code the live app uses (rating.technical_score on the last
TECH_WINDOW bars, what the screener reads). The top fifth by score is held to the next month's last session.
Ties go to the stock more liquid on that day, as in the buy list. Breaking them by watchlist order would leak the
future, since the most-traded list is today's. Costs: the share of the top fifth replaced each month, bought and
sold at the fee per side set in My profile.

A score "works" when its top fifth beat the average stock after costs by more than luck explains (t >= MIN_T), over
the whole history and over the last RECENT_YEARS as well. Only then may it order the buy list (final.buy_list).

CLI:  python -m app.picks egx_top
"""
from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from .data import InsufficientHistory, SymbolNotFound, fetch_ohlcv
from .rating import technical_score
from .screener import get_universe

HISTORY = "10y"
TECH_WINDOW = 250      # bars the live rating reads: the screener's 1-year daily history
TOP_SHARE = 0.2        # the top fifth is held...
MIN_TOP = 3            # ...but never fewer stocks than this
TOP_N = 5              # also reported: just the top 5, as many as Pick a trade shows
MIN_STOCKS = 15        # fewer rankable stocks in a month than this: the month is skipped
MAX_MOVE = 0.8         # a month's move beyond ±80% is taken as a data error (an unadjusted bonus issue) and left out
STALE_DAYS = 7         # a stock whose last bar in a month is this much older than the month's last session was suspended
MIN_MONTHS = 36        # fewer months than this: too little history to judge a score
MIN_T = 2.0            # luck check: the average monthly gain over its standard error
RECENT_YEARS = 3
BENCHMARKS = {"egx": ("EGX30", "EGX 30"), "other": ("^GSPC", "S&P 500")}
PARALLEL = True        # tests switch this off so monkeypatched data reaches the workers
MAX_WORKERS = 6        # more connections at once than this and TradingView starts turning some away

# key -> label, what it ranks by. Every score comes from the technical scorecard, so the live buy list can use it.
SCORES = {
    "technical": ("Technical score", "The rating's technical scorecard: averages, their slope, 6-month momentum, RSI and the 52-week high."),
    "rsi": ("RSI, highest first", "The strongest recent buying first (RSI 14)."),
    "nearHigh": ("Nearest its 52-week high", "Stocks trading closest to their high of the past year first."),
    "momentum": ("6-month return", "The biggest rise over the past 6 months first."),
    "oversold": ("RSI, lowest first", "Buying weakness: the most oversold stocks first (RSI 14)."),
}
VERDICTS = {"works": "Works", "faded": "Faded lately", "unproven": "No reliable edge", "hurts": "Worse than average",
            "few": "Too little history"}

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data"
_running: set[str] = set()
_errors: dict[str, str] = {}
_lock = threading.Lock()


def scores_from(tech: dict | None) -> dict[str, float]:
    """Each ranking score from a technical scorecard (rating.technical_score); a score is left out when its item is."""
    if not tech:
        return {}
    val = {i["key"]: float(i["value"]) for i in tech.get("items", []) if i["status"] != "na" and i.get("value") is not None}
    out = {"technical": float(tech["pct"])} if tech.get("pct") is not None else {}
    if "rsi" in val:
        out |= {"rsi": val["rsi"], "oversold": -val["rsi"]}
    for key, item in (("nearHigh", "nearHigh"), ("momentum", "momentum")):
        if item in val:
            out[key] = val[item]
    return out


def month_rows(df: pd.DataFrame, scored: bool = True) -> dict[str, dict]:
    """{"YYYY-MM": {"date", "close", "adtv", "scores"}} at each month's last bar, each from bars up to that day only."""
    last = pd.Series(range(len(df)), index=df.index.strftime("%Y-%m")).groupby(level=0).max()
    value = (df["Close"] * df["Volume"]).rolling(20).mean()
    out = {}
    for month, pos in last.items():
        pos = int(pos)
        row = {"date": df.index[pos].strftime("%Y-%m-%d"), "close": float(df["Close"].iloc[pos])}
        if scored:
            v = value.iloc[pos]
            row["adtv"] = None if pd.isna(v) else float(v)
            row["scores"] = (scores_from(technical_score(df.iloc[pos + 1 - TECH_WINDOW: pos + 1], "1d"))
                             if pos + 1 >= TECH_WINDOW else {})
        out[month] = row
    return out


def _fetch_rows(symbol: str, scored: bool = True) -> dict:
    try:
        resolved, df, meta = fetch_ohlcv(symbol, "1d", HISTORY)
    except (SymbolNotFound, InsufficientHistory):
        return {"symbol": symbol, "error": "no data"}
    except Exception as e:  # one bad symbol shouldn't sink the run
        return {"symbol": symbol, "error": str(e)[:80]}
    stock = bool(meta.get("currency"))  # indices have no currency and no traded value: they can't be bought
    return {"symbol": symbol, "resolved": resolved, "stock": stock, "rows": month_rows(df, scored and stock)}


# --- the statistics ---------------------------------------------------------------------------------

def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _t(xs: list[float]) -> float | None:
    """The mean over its standard error: how many times bigger a monthly gain is than luck would give."""
    if len(xs) < 3:
        return None
    m = _mean(xs)
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    return round(m / (sd / math.sqrt(len(xs))), 2) if sd > 0 else None


def _pct(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(x * 100, nd)


def _cagr(monthly: list[float]) -> float | None:
    """Yearly growth rate of a monthly-rebalanced holding with these monthly returns."""
    if not monthly:
        return None
    g = math.prod(1 + r for r in monthly)
    return _pct(g ** (12 / len(monthly)) - 1, 1) if g > 0 else -100.0


def _stale(day: str, month_end: str) -> bool:
    return (pd.Timestamp(month_end) - pd.Timestamp(day)).days > STALE_DAYS


def periods_from(stocks: dict[str, dict], bench: dict | None, min_adtv: float, now: pd.Timestamp | None = None) -> tuple[list[dict], int]:
    """Each holding month: the stocks that could be ranked at its start, with their scores, liquidity and next-month
    return. The month under way is left out (it hasn't ended). Returns the months and how many moves were dropped
    as data errors."""
    current = (now or pd.Timestamp.now()).strftime("%Y-%m")
    months = sorted({m for rows in stocks.values() for m in rows if m < current})
    month_end = {m: max(rows[m]["date"] for rows in stocks.values() if m in rows) for m in months}
    periods, dropped = [], 0
    for m, nxt in zip(months, months[1:]):
        cands = []
        for sym, rows in stocks.items():
            a, b = rows.get(m), rows.get(nxt)
            if not a or not b or _stale(a["date"], month_end[m]) or _stale(b["date"], month_end[nxt]):
                continue
            if a.get("adtv") is None or a["adtv"] < min_adtv or not a["close"]:
                continue
            ret = b["close"] / a["close"] - 1
            if abs(ret) >= MAX_MOVE:
                dropped += 1
                continue
            cands.append((sym, a.get("scores") or {}, a["adtv"], ret))
        if len(cands) < MIN_STOCKS:
            continue
        b_ret = bench[nxt]["close"] / bench[m]["close"] - 1 if bench and m in bench and nxt in bench else None
        periods.append({"month": m, "date": month_end[m], "next": month_end[nxt], "cands": cands,
                        "avg": _mean([c[3] for c in cands]), "bench": b_ret})
    return periods, dropped


def verdict(s: dict) -> tuple[str, str]:
    """works / faded / hurts / unproven / few, and why."""
    n, net, t, rec = s["months"], s["netPct"], s["t"], s["recent"]
    if n < MIN_MONTHS or net is None or t is None:
        return "few", f"Only {n} months to judge; {MIN_MONTHS} or more are needed."
    if net > 0 and t >= MIN_T:
        if rec["netPct"] is not None and rec["netPct"] > 0:
            return "works", (f"The top fifth beat the average stock by {net:+.2f}% a month after costs, more than luck explains "
                             f"(t {t:.1f}), and it still did over the last {RECENT_YEARS} years ({rec['netPct']:+.2f}%).")
        lately = "no months" if rec["netPct"] is None else f"{rec['netPct']:+.2f}%"
        return "faded", (f"It beat the average stock by {net:+.2f}% a month after costs over all the history, but not over "
                         f"the last {RECENT_YEARS} years ({lately}).")
    if net < 0 and t <= -MIN_T:
        return "hurts", f"The top fifth did worse than the average stock ({net:+.2f}% a month after costs), by more than luck explains."
    return "unproven", (f"{net:+.2f}% a month against the average stock after costs, within what luck explains "
                        f"(t {t:.1f}; {MIN_T:g} or more needed).")


def score_result(key: str, periods: list[dict], fee_pct: float) -> dict:
    """One score's record: its top fifth (and top 5) each month against the average of the stocks it could rank."""
    fee = fee_pct / 100
    label, about = SCORES[key]
    series, held, held5 = [], None, None
    for p in periods:
        c = [(s, sc[key], adtv, r) for s, sc, adtv, r in p["cands"] if key in sc]
        if len(c) < MIN_STOCKS:
            continue
        c.sort(key=lambda x: (-x[1], -x[2], x[0]))  # higher score first; ties to the more liquid stock that day
        n = max(MIN_TOP, round(len(c) * TOP_SHARE))
        top, top5 = c[:n], c[:TOP_N]
        names, names5 = {x[0] for x in top}, {x[0] for x in top5}
        turn = 1.0 if held is None else 1 - len(names & held) / len(names)
        turn5 = 1.0 if held5 is None else 1 - len(names5 & held5) / len(names5)
        held, held5 = names, names5
        avg, t_ret, t5 = _mean([x[3] for x in c]), _mean([x[3] for x in top]), _mean([x[3] for x in top5])
        series.append({"date": p["date"], "top": t_ret, "bottom": _mean([x[3] for x in c[-n:]]), "avg": avg,
                       "held": t_ret - 2 * fee * turn, "net": t_ret - avg - 2 * fee * turn,
                       "net5": t5 - avg - 2 * fee * turn5, "turnover": turn})
    net = [s["net"] for s in series]
    since = (pd.Timestamp(series[-1]["date"]) - pd.DateOffset(years=RECENT_YEARS)).strftime("%Y-%m-%d") if series else None
    recent = [s["net"] for s in series if since and s["date"] > since]   # the last RECENT_YEARS x 12 months
    years: dict[str, list[float]] = {}
    for s in series:
        years.setdefault(s["date"][:4], []).append(s["net"])
    out = {
        "key": key, "label": label, "about": about, "months": len(series),
        "topPct": _pct(_mean([s["top"] for s in series])), "bottomPct": _pct(_mean([s["bottom"] for s in series])),
        "avgPct": _pct(_mean([s["avg"] for s in series])),
        "excessPct": _pct(_mean([s["top"] - s["avg"] for s in series])), "netPct": _pct(_mean(net)), "t": _t(net),
        "beatPct": _pct(_mean([1.0 if x > 0 else 0.0 for x in net]), 0) if net else None,
        "turnoverPct": _pct(_mean([s["turnover"] for s in series[1:]]), 0) if len(series) > 1 else None,
        "top5NetPct": _pct(_mean([s["net5"] for s in series])), "top5T": _t([s["net5"] for s in series]),
        "recent": {"since": since, "months": len(recent), "netPct": _pct(_mean(recent)), "t": _t(recent)},
        "byYear": {y: _pct(_mean(xs)) for y, xs in sorted(years.items())},
        "cagr": _cagr([s["held"] for s in series]),
    }
    out["verdict"], out["verdictText"] = verdict(out)
    out["verdictLabel"] = VERDICTS[out["verdict"]]
    return out


def evaluate(stocks: dict[str, dict], bench: dict | None, fee_pct: float = 0.0, min_adtv: float = 0.0,
             now: pd.Timestamp | None = None) -> dict:
    """Every score's record from month rows ({symbol: month_rows(...)}) and the benchmark's month rows."""
    periods, dropped = periods_from(stocks, bench, min_adtv, now)
    bench_rets = [p["bench"] for p in periods if p["bench"] is not None]
    return {
        "months": len(periods),
        "since": periods[0]["date"] if periods else None,
        "to": periods[-1]["next"] if periods else None,
        "dropped": dropped,
        "stocksPerMonth": sorted(len(p["cands"]) for p in periods)[len(periods) // 2] if periods else 0,
        "avgStock": {"pct": _pct(_mean([p["avg"] for p in periods])), "cagr": _cagr([p["avg"] for p in periods])},
        "bench": {"pct": _pct(_mean(bench_rets)), "cagr": _cagr(bench_rets), "months": len(bench_rets)},
        "scores": [score_result(k, periods, fee_pct) for k in SCORES],
    }


def run(universe: str, symbols: list[str] | None = None, fee_pct: float = 0.0, min_adtv: float = 0.0,
        now: pd.Timestamp | None = None) -> dict:
    symbols = list(dict.fromkeys(symbols or get_universe(universe)["symbols"]))
    bench_code, bench_label = BENCHMARKS["egx" if universe.startswith("egx") else "other"]
    t0 = time.perf_counter()
    bench = _fetch_rows(bench_code, False)  # on its own first: every month is measured against it
    if PARALLEL and len(symbols) > 1:
        with ProcessPoolExecutor(max_workers=max(1, min(len(symbols), MAX_WORKERS, (os.cpu_count() or 2) - 1))) as pool:
            rows = list(pool.map(_fetch_rows, symbols))
    else:
        rows = [_fetch_rows(s) for s in symbols]
    # the feed turns away some of many connections at once: one more try each, one at a time
    rows = [_fetch_rows(r["symbol"]) if r.get("error") == "no data" else r for r in rows]
    if bench.get("error"):
        bench = _fetch_rows(bench_code, False)
    stocks = {r["resolved"]: r["rows"] for r in rows if "error" not in r and r["stock"]}
    result = evaluate(stocks, bench.get("rows"), fee_pct, min_adtv, now)
    return {
        "universe": universe, "interval": "1d",
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "seconds": round(time.perf_counter() - t0, 1),
        "symbols": len(stocks),
        "skipped": [f"{r['symbol']} ({r['error']})" for r in rows if "error" in r]
                   + [f"{r['symbol']} (an index)" for r in rows if "error" not in r and not r["stock"]],
        "feePct": fee_pct, "minAdtv": min_adtv,
        "topSharePct": round(TOP_SHARE * 100), "topN": TOP_N, "minT": MIN_T, "recentYears": RECENT_YEARS,
        "benchmark": {"symbol": bench.get("resolved") or bench_code, "label": bench_label,
                      "error": bench.get("error")},
    } | result


# --- which score may order the buy list -------------------------------------------------------------

RANK_UNIVERSE = "egx_top"  # the broadest EGX test: its verdict orders any EGX buy list


def ranker(universe: str = RANK_UNIVERSE) -> dict | None:
    """The score the buy list may order by: the one that works with the strongest luck check, or None."""
    res = load(universe)
    ok = [s for s in (res or {}).get("scores", []) if s["verdict"] == "works"]
    if not ok:
        return None
    best = max(ok, key=lambda s: s["t"])
    return {"key": best["key"], "label": best["label"], "netPct": best["netPct"], "t": best["t"],
            "universe": universe, "generatedAt": res["generatedAt"]}


# --- cache on disk + background runs ------------------------------------------------------------------

def _dir() -> Path:
    return Path(os.environ.get("PICKS_DIR") or DEFAULT_DIR)


def _file(universe: str) -> Path:
    return _dir() / f"picks_{universe}.json"


def load(universe: str) -> dict | None:
    p = _file(universe)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save(result: dict) -> None:
    p = _file(result["universe"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(result), encoding="utf-8")
    tmp.replace(p)


def status(universe: str) -> dict:
    with _lock:
        return {"running": universe in _running, "error": _errors.get(universe)}


def start(universe: str, fee_pct: float = 0.0, min_adtv: float = 0.0) -> bool:
    """Run in a background thread; False if this watchlist is already running."""
    with _lock:
        if universe in _running:
            return False
        _running.add(universe)
        _errors.pop(universe, None)

    def work():
        try:
            save(run(universe, fee_pct=fee_pct, min_adtv=min_adtv))
        except Exception as e:
            with _lock:
                _errors[universe] = str(e)[:200]
        finally:
            with _lock:
                _running.discard(universe)

    threading.Thread(target=work, daemon=True).start()
    return True


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles default to cp1252
    from .profile import load as load_profile  # the CLI uses the fee and liquidity floor saved in My profile
    uni = sys.argv[1] if len(sys.argv) > 1 else RANK_UNIVERSE
    rules = load_profile().settings
    res = run(uni, fee_pct=rules.feePct, min_adtv=rules.minAdtv)
    save(res)
    print(f"{res['symbols']} stocks, {res['months']} months ({res['since']} .. {res['to']}), "
          f"{res['stocksPerMonth']} ranked a month; {res['seconds']}s; skipped: {', '.join(res['skipped']) or 'none'}")
    print(f"average stock {res['avgStock']['pct']:+.2f}%/month ({res['avgStock']['cagr']:+.1f}%/yr); "
          f"{res['benchmark']['label']} {res['bench']['pct'] or 0:+.2f}%/month ({res['bench']['cagr'] or 0:+.1f}%/yr)")
    for s in res["scores"]:
        print(f"  {s['label']:<26} top fifth {s['topPct'] or 0:+.2f}%  vs avg after costs {s['netPct'] or 0:+.2f}%  "
              f"t {s['t'] or 0:4.1f}  last {RECENT_YEARS}y {s['recent']['netPct'] or 0:+.2f}%  -> {s['verdictLabel']}")
