"""Live record of the buy list: every Buy call the app makes is written down with its price, then scored after one
and three months against EGX 30.

The picks test replays history; this can't be touched by hindsight. A call is logged whenever a daily buy list is
built (the Decide and Pick a trade pages), and, when switched on (the default), once after every EGX session for the
most-traded list, so the record doesn't depend on when you look. A stock logged in the last REPEAT_DAYS isn't logged
again: a stock that stays a Buy for weeks would otherwise count one run many times.

Each call is measured from the close of the session it was made on: its return after HORIZONS sessions next to
EGX 30's over the same days, and whether its plan reached the target or the stop first. Kept in data/pick_log.json.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import date
from pathlib import Path

import pandas as pd

from . import alerts, backup, profile
from .backtest import plan_outcome
from .data import fetch_ohlcv

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data"
HORIZONS = {"1m": (21, "1 month"), "3m": (63, "3 months")}   # sessions after the call
PLAN_BARS = 63          # the plan gets this many sessions to reach its target or stop
REPEAT_DAYS = 30
BENCHMARK = ("EGX30", "EGX 30")
AUTO_UNIVERSE = "egx_top"
RETRY_MIN = 30
SCORE_EVERY_H = 12      # open picks are checked against new bars this often
_lock = threading.RLock()


def _file() -> Path:
    return Path(os.environ.get("PICKS_DIR") or DEFAULT_DIR) / "pick_log.json"


def load() -> dict:
    p = _file()
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    return {"auto": {"on": True, "universe": AUTO_UNIVERSE}, "picks": [], "lastAuto": None, "lastTry": None,
            "lastScore": None, "lastError": None} | st


def _save(st: dict) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    tmp.replace(p)
    backup.mirror(p, p.name, profile.load().settings.backupDir)  # off the computer too, when set


def set_auto(on: bool) -> dict:
    with _lock:
        st = load()
        st["auto"] = st["auto"] | {"on": on}
        _save(st)
        return st["auto"]


def _code(symbol: str) -> str:
    """EGX:COMI and COMI.CA are the same stock (TradingView and Yahoo codes)."""
    s = symbol.upper()
    return s[4:] if s.startswith("EGX:") else s[:-3] if s.endswith(".CA") else s


def record(buys: dict, universe: str, source: str, now: pd.Timestamp | None = None) -> int:
    """Log the Buy calls of a buy list (final.buy_list). Returns how many were added."""
    now = now or pd.Timestamp.now(tz="UTC")
    added = 0
    with _lock:
        st = load()
        last_seen = {}
        for p in st["picks"]:
            last_seen[_code(p["symbol"])] = max(last_seen.get(_code(p["symbol"]), ""), p["date"])
        results = buys.get("results", [])
        for rank, c in enumerate(results, 1):
            if c["decision"]["group"] != "Buy" or not c.get("lastBar") or not c.get("last"):
                continue
            seen = last_seen.get(_code(c["symbol"]))
            if seen and (date.fromisoformat(c["lastBar"]) - date.fromisoformat(seen)).days < REPEAT_DAYS:
                continue
            lv = c.get("levels") or {}
            st["picks"].append({
                "id": f"{c['symbol']}|{c['lastBar']}", "symbol": c["symbol"], "name": c.get("name") or c["symbol"],
                "universe": universe, "source": source, "call": c["decision"]["key"], "callLabel": c["decision"]["label"],
                "rank": rank, "of": len(results), "rankedBy": (buys.get("rankedBy") or {}).get("key"),
                "date": c["lastBar"], "price": c["last"],
                "entry": lv.get("entry"), "stop": lv.get("stop"), "target": lv.get("target"), "rr": lv.get("rr"),
                "scores": c.get("scores") or {}, "loggedAt": now.isoformat(timespec="seconds"), "status": "open", "results": {},
            })
            last_seen[_code(c["symbol"])] = c["lastBar"]
            added += 1
        if added:
            _save(st)
    return added


def _closes_by_day(df: pd.DataFrame) -> pd.Series:
    return pd.Series(df["Close"].to_numpy(dtype=float), index=df.index.strftime("%Y-%m-%d"))


def _on_or_before(closes: pd.Series | None, day: str) -> float | None:
    """The last close on or before `day` (closes indexed by YYYY-MM-DD, oldest first)."""
    if closes is None:
        return None
    k = int(closes.index.searchsorted(day, side="right")) - 1
    return float(closes.iloc[k]) if k >= 0 else None


def _score_one(pick: dict, df: pd.DataFrame, bench: pd.Series | None) -> dict:
    """The pick with whatever outcome is known by now filled in."""
    days = df.index.strftime("%Y-%m-%d")
    i = int(days.searchsorted(pick["date"]))
    if i >= len(df):
        return pick
    base = float(df["Close"].iloc[i])
    res = dict(pick.get("results") or {})
    for key, (bars, _) in HORIZONS.items():
        if key in res or i + bars >= len(df):
            continue
        j = i + bars
        ret = float(df["Close"].iloc[j]) / base - 1
        start, end = _on_or_before(bench, days[i]), _on_or_before(bench, days[j])
        b = end / start - 1 if start and end else None
        res[key] = {"date": days[j], "retPct": round(ret * 100, 2), "benchPct": None if b is None else round(b * 100, 2),
                    "excessPct": None if b is None else round((ret - b) * 100, 2)}
    out = pick | {"results": res, "base": round(base, 4)}
    entry, stop, target = pick.get("entry"), pick.get("stop"), pick.get("target")
    if entry and stop and target and stop < entry < target and "plan" not in pick:
        rr = (target - entry) / (entry - stop)
        o = plan_outcome(df, i, {"entry": entry, "stop": stop, "target": target, "side": "long", "rr": rr}, PLAN_BARS)
        # a "timeout" before the plan's time is up only means the history ends: wait for more bars
        if o and (o[0] != "timeout" or i + PLAN_BARS <= len(df) - 1):
            out["plan"] = {"outcome": o[0], "R": o[1]}
    plan_done = "plan" in out or not (entry and stop and target and stop < entry < target)
    if all(k in res for k in HORIZONS) and plan_done:
        out["status"] = "done"
    return out


def score(fetch=None, now: pd.Timestamp | None = None) -> int:
    """Fill in what each open pick has done since; returns how many are now settled."""
    fetch = fetch or fetch_ohlcv
    now = now or pd.Timestamp.now(tz="UTC")
    settled = 0
    with _lock:
        st = load()
        try:
            _, bdf, _ = fetch(BENCHMARK[0], "1d", "2y")
            bench = _closes_by_day(bdf)
        except Exception:
            bench = None
        for k, p in enumerate(st["picks"]):
            if p["status"] != "open":
                continue
            try:
                _, df, _ = fetch(p["symbol"], "1d", "2y")
            except Exception as e:  # no data right now: try again next time
                st["lastError"] = f"{p['symbol']}: {str(e)[:80]}"
                continue
            new = _score_one(p, df, bench)
            settled += new["status"] != "open"
            st["picks"][k] = new
        st["lastScore"] = now.isoformat(timespec="seconds")
        _save(st)
    return settled


def _mean(xs: list[float]) -> float | None:
    return round(sum(xs) / len(xs), 2) if xs else None


def report(fee_pct: float, limit: int = 60) -> dict:
    """The record so far: per horizon, how the calls did against EGX 30 (also after costs), the plans, the newest calls."""
    st = load()
    cost = 2 * fee_pct
    horizons = []
    for key, (bars, label) in HORIZONS.items():
        rs = [p["results"][key] for p in st["picks"] if key in (p.get("results") or {})]
        ex = [r["excessPct"] for r in rs if r["excessPct"] is not None]
        horizons.append({"key": key, "label": label, "sessions": bars, "n": len(rs),
                         "retPct": _mean([r["retPct"] for r in rs]), "benchPct": _mean([r["benchPct"] for r in rs if r["benchPct"] is not None]),
                         "excessPct": _mean(ex), "netPct": None if not ex else round(sum(ex) / len(ex) - cost, 2),
                         "beatPct": round(100 * sum(x > 0 for x in ex) / len(ex)) if ex else None})
    plans = [p["plan"] for p in st["picks"] if p.get("plan")]
    share = lambda o: round(100 * sum(x["outcome"] == o for x in plans) / len(plans)) if plans else None
    return {
        "auto": st["auto"], "lastAuto": st["lastAuto"], "lastScore": st["lastScore"], "lastError": st["lastError"],
        "benchmark": BENCHMARK[1], "costPct": round(cost, 3),
        "total": len(st["picks"]), "open": sum(p["status"] == "open" for p in st["picks"]),
        "since": min((p["date"] for p in st["picks"]), default=None),
        "horizons": horizons,
        "plan": {"n": len(plans), "targetPct": share("target"), "stopPct": share("stop"), "timeoutPct": share("timeout"),
                 "avgR": _mean([x["R"] for x in plans])},
        "picks": sorted(st["picks"], key=lambda p: (p["date"], -p["rank"]), reverse=True)[:limit],
    }


# --- automatic: once after every session ------------------------------------------------------------

def tick(build, now=None) -> None:
    """Build the buy list once per closed session (when switched on) and settle open picks once a day.
    `build(universe)` returns a final.buy_list answer (main wires it so the page's cache is filled too)."""
    now = now or alerts.cairo_now()
    holidays = profile.load().settings.holidays
    st = load()
    session = alerts.last_session(now, holidays).isoformat()
    retry_ok = st["lastTry"] is None or time.time() - st["lastTry"] >= RETRY_MIN * 60
    if st["auto"]["on"] and st["lastAuto"] != session and retry_ok and not alerts.in_session(now, holidays):
        with _lock:
            st = load()
            st["lastTry"] = time.time()
            _save(st)
        universe = st["auto"]["universe"]
        try:
            record(build(universe), universe, "auto")
            with _lock:
                st = load()
                st.update(lastAuto=session, lastError=None)
                _save(st)
        except Exception as e:
            with _lock:
                st = load()
                st["lastError"] = f"automatic buy list: {str(e)[:120]}"
                _save(st)
    st = load()
    stale = st["lastScore"] is None or pd.Timestamp.now(tz="UTC") - pd.Timestamp(st["lastScore"]) >= pd.Timedelta(hours=SCORE_EVERY_H)
    if any(p["status"] == "open" for p in st["picks"]) and stale:
        score()


def _loop(build) -> None:
    while True:
        try:
            tick(build)
        except Exception as e:  # never let the background thread die
            try:
                with _lock:
                    st = load()
                    st["lastError"] = str(e)[:120]
                    _save(st)
            except Exception:
                pass
        time.sleep(300)


def start_background(build) -> None:
    if os.environ.get("PATTERN_NO_ALERTS"):
        return
    threading.Thread(target=_loop, args=(build,), name="pick-log", daemon=True).start()
