"""Save the EGX company figures after every session, so the fundamentals get a history.

The buy checklist, the rating and fair value all lean on company figures (P/E, P/B, ROE, growth, margins, debt...),
but TradingView's screener only gives today's, so none of them can be backtested. A copy saved after each session, as
it stood that day, builds the point-in-time history a backtest needs. After about a year, value and profitability
(which studies of the EGX found do predict returns) can be put through the same picks test as the price scores.

Each copy also holds every stock's traded value, so the most-traded list of that day can be rebuilt later: a test on
it won't be flattered by using today's winners. Each copy says when it was taken; a test should only use it from then
on, since figures published over a weekend land in the next copy after them.

One gzipped JSON file per session in data/snapshots (about 50 KB each). They can't be fetched again later, so each
is also copied to the extra backup folder when one is set in My profile.

CLI:  python -m app.snapshots      (take one now, for the latest closed session)
"""
from __future__ import annotations

import gzip
import json
import os
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path

from . import alerts, backup, egx, profile

DEFAULT_DIR = Path(__file__).resolve().parent.parent / "data" / "snapshots"
RETRY_MIN = 30   # after a failed try, wait this long before the next
PREFIX = "fundamentals-"
_state = {"lastTry": None, "lastError": None}
_lock = threading.Lock()


def _dir() -> Path:
    return Path(os.environ.get("SNAPSHOT_DIR") or DEFAULT_DIR)


def _file(session: date | str) -> Path:
    return _dir() / f"{PREFIX}{session if isinstance(session, str) else session.isoformat()}.json.gz"


def days() -> list[str]:
    """Sessions with a saved copy, oldest first."""
    d = _dir()
    return sorted(p.name[len(PREFIX):-len(".json.gz")] for p in d.glob(f"{PREFIX}*.json.gz")) if d.exists() else []


def load(session: str) -> dict | None:
    p = _file(session)
    return json.loads(gzip.decompress(p.read_bytes()).decode("utf-8")) if p.exists() else None


def take(session: date, now: datetime | None = None) -> dict:
    """Fetch the figures now and save them as `session`'s copy. Returns what was saved (without the stocks)."""
    funds = egx.fetch_fundamentals()
    now = now or alerts.cairo_now()
    doc = {"session": session.isoformat(), "takenAt": now.isoformat(timespec="seconds"), "asOf": funds["asOf"],
           "source": "TradingView screener", "stocks": funds["stocks"]}
    p = _file(session)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(doc, separators=(",", ":")).encode("utf-8")))
    tmp.replace(p)
    backup.mirror(p, f"snapshots/{p.name}", profile.load().settings.backupDir)  # off the computer too, when set
    return {k: doc[k] for k in ("session", "takenAt")} | {"stocks": len(doc["stocks"])}


def due(now: datetime, holidays=(), last_try: float | None = None) -> date | None:
    """The session to save now, or None: outside trading hours, when the latest closed session has no copy yet."""
    if alerts.in_session(now, holidays):
        return None
    if last_try is not None and time.time() - last_try < RETRY_MIN * 60:
        return None
    session = alerts.last_session(now, holidays)
    return None if _file(session).exists() else session


def tick(now: datetime | None = None) -> dict | None:
    now = now or alerts.cairo_now()
    with _lock:
        session = due(now, profile.load().settings.holidays, _state["lastTry"])
        if session is None:
            return None
        _state["lastTry"] = time.time()
        try:
            out = take(session, now)
            _state["lastError"] = None
            return out
        except Exception as e:  # offline or the screener changed: try again later
            _state["lastError"] = str(e)[:160]
            return None


def status() -> dict:
    ds = days()
    size = sum(p.stat().st_size for p in _dir().glob(f"{PREFIX}*.json.gz")) if ds else 0
    return {"count": len(ds), "first": ds[0] if ds else None, "last": ds[-1] if ds else None,
            "sizeKB": round(size / 1024), "lastError": _state["lastError"]}


def _loop() -> None:
    while True:
        try:
            tick()
        except Exception:
            pass  # never let the background thread die
        time.sleep(300)


def start_background() -> None:
    if os.environ.get("PATTERN_NO_ALERTS"):
        return
    threading.Thread(target=_loop, name="snapshots", daemon=True).start()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    s = alerts.last_session(alerts.cairo_now(), profile.load().settings.holidays)
    print(take(s))
