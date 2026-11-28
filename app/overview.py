"""Where a stock stands and where it is heading, in plain words: the big picture above the details.

It reads three views of different length and says whether they agree:
    long term      the trend phase, from price against its mid- and long-term averages and the long one's slope
    next period    the chart outlook's bias (app/outlook.py: patterns, short trend, levels)
    Elliott wave   the direction of the wave under way (app/elliott.py)
and adds where price sits now (recent change, place in its range, distance to the averages, momentum), the paths
up and down, and the level that would change the long-term picture.

A summary of the chart readings beside it, not a forecast.
"""
from __future__ import annotations

import pandas as pd

# interval -> (mid average, long average, bars the long average's slope is measured over, bar word)
AVERAGES = {"1h": (50, 200, 20, "hour"), "1d": (50, 200, 20, "day"), "1wk": (10, 40, 4, "week"), "1mo": (6, 12, 3, "month")}
# interval -> the past changes shown, as (calendar span back, label)
D, M = pd.DateOffset(days=1), pd.DateOffset(months=1)
CHANGES = {
    "1h": ((D, "1 day"), (pd.DateOffset(weeks=1), "1 week"), (M, "1 month")),
    "1d": ((M, "1 month"), (pd.DateOffset(months=3), "3 months"), (pd.DateOffset(years=1), "1 year")),
    "1wk": ((M, "1 month"), (pd.DateOffset(months=3), "3 months"), (pd.DateOffset(years=1), "1 year")),
    "1mo": ((pd.DateOffset(months=3), "3 months"), (pd.DateOffset(years=1), "1 year"), (pd.DateOffset(years=3), "3 years")),
}
# interval -> the range price is placed in, as (calendar span back, label)
RANGES = {"1h": (M, "1-month"), "1d": (pd.DateOffset(years=1), "1-year"), "1wk": (pd.DateOffset(years=1), "1-year"),
          "1mo": (pd.DateOffset(years=3), "3-year")}
SLOPE_FLAT = 0.01  # the long average moved less than 1% over its slope window: flat

PHASES = {
    # key: (label, direction, what it means, tone)
    "uptrend": ("Uptrend", 1, "price is above its rising long-term average and above the mid-term one", "good"),
    "pullback": ("Pullback in an uptrend", 1, "the long-term trend is up, but price has dipped below its mid-term average", "caution"),
    "weakening": ("Uptrend weakening", -1, "price fell below its long-term average while that average is still rising", "caution"),
    "sideways": ("Sideways", 0, "the long-term average is flat, so there is no clear trend", "caution"),
    "between": ("Sideways", 0, "price is caught between its mid- and long-term averages, so there is no clear trend", "caution"),
    "recovering": ("Trying to turn up", 1, "price is back above its long-term average while that average is still falling", "caution"),
    "rebound": ("Bounce in a downtrend", -1, "the long-term trend is down, but price has bounced above its mid-term average", "caution"),
    "downtrend": ("Downtrend", -1, "price is below its falling long-term average and below the mid-term one", "bad"),
}
WORD = {1: "up", -1: "down", 0: "flat"}
ELLIOTT_WITH_TREND = {"3", "5", "B", "new"}  # these waves move the count's way; 4, A and C move against it


def _fmt(x: float) -> str:
    return f"{x:,.2f}" if abs(x) >= 1 else f"{x:.5f}"


def _pct(x: float) -> str:
    return f"{x:+.1f}%".replace("-", "−")


def _rsi(close: pd.Series, n: int = 14) -> float | None:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean().iloc[-1]
    if pd.isna(gain) or pd.isna(loss):
        return None
    return 100.0 if loss == 0 else float(100 - 100 / (1 + gain / loss))


def phase(close: pd.Series, interval: str) -> dict | None:
    """The long-term trend phase, or None on too short a history."""
    mid_n, long_n, slope_n, bar = AVERAGES.get(interval, AVERAGES["1d"])
    if len(close) < long_n + slope_n:
        return None
    last = float(close.iloc[-1])
    mid = float(close.rolling(mid_n).mean().iloc[-1])
    long_avg = close.rolling(long_n).mean()
    lng, before = float(long_avg.iloc[-1]), float(long_avg.iloc[-1 - slope_n])
    slope = (lng - before) / before
    rising, falling = slope > SLOPE_FLAT, slope < -SLOPE_FLAT
    above_long, above_mid = last > lng, last > mid
    if rising:
        key = ("uptrend" if above_mid else "pullback") if above_long else "weakening" if not above_mid else "between"
    elif falling:
        key = ("downtrend" if not above_mid else "rebound") if not above_long else "recovering" if above_mid else "between"
    else:
        key = "sideways"
    label, direction, means, tone = PHASES[key]
    return {"key": key, "label": label, "direction": direction, "means": means, "tone": tone,
            "mid": mid, "long": lng, "midN": mid_n, "longN": long_n, "bar": bar,
            "slope": "rising" if rising else "falling" if falling else "flat"}


def _elliott_direction(e: dict) -> int:
    if e["read"] in ("broken", "turn"):
        return 0
    d = 1 if e["direction"] == "up" else -1
    return d if e["wave"] in ELLIOTT_WITH_TREND else -d


def _elliott_words(e: dict) -> str:
    wave = "a new move" if e["wave"] == "new" else f"wave {e['wave']}"
    if e["read"] in ("broken", "turn"):
        return f"the {'rising' if e['direction'] == 'up' else 'falling'} count broke at {_fmt(e['invalidation'])}; no reliable count now"
    s = (f"{wave} of a {'rise' if e['direction'] == 'up' else 'fall'}, usually ending near {_fmt(e['target'])}; "
         f"the count is wrong past {_fmt(e['invalidation'])}")
    ch = e.get("channel")
    if ch:
        s += f". Its channel line is near {_fmt(ch['aim'])} today"
    return s


def _names(views: list[dict], start: bool = False) -> str:
    """The views' names as a list in a sentence ("long term, next week and Elliott wave"), capitalised at its start."""
    names = [n if n.startswith("Elliott") else n[0].lower() + n[1:] for n in (v["name"] for v in views)]
    s = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return s[0].upper() + s[1:] if start else s


def _agreement(views: list[dict]) -> str:
    """Whether the views point the same way, naming them when they don't."""
    up = [v for v in views if v["dir"] == "up"]
    down = [v for v in views if v["dir"] == "down"]
    flat = len(views) - len(up) - len(down)
    if len(up) == len(views):
        return f"{_names(views, start=True)} all point up."
    if len(down) == len(views):
        return f"{_names(views, start=True)} all point down."
    if up and not down:
        return (f"Mostly up: {_names(up)} point{'s' if len(up) == 1 else ''} up, the rest show no direction." if len(up) > flat
                else f"Leaning up at most: only {_names(up)} point{'s' if len(up) == 1 else ''} up.")
    if down and not up:
        return (f"Mostly down: {_names(down)} point{'s' if len(down) == 1 else ''} down, the rest show no direction." if len(down) > flat
                else f"Leaning down at most: only {_names(down)} point{'s' if len(down) == 1 else ''} down.")
    if up and down:
        return f"Mixed: {_names(up)} point{'s' if len(up) == 1 else ''} up, {_names(down)} down."
    return "No view points either way: no clear direction."


def _back(close: pd.Series, span: pd.DateOffset) -> float | None:
    """The close `span` before the last bar, or None when the history doesn't reach back that far (a few days' slack)."""
    last_t = close.index[-1]
    when = last_t - span
    if close.index[0] > when + (last_t - when) * 0.02 + pd.Timedelta(hours=1):
        return None
    return float(close[close.index <= when].iloc[-1]) if (close.index <= when).any() else float(close.iloc[0])


def overview(df: pd.DataFrame, interval: str, outlook: dict | None, waves: dict | None) -> dict | None:
    """Where the stock stands now and where it is heading, from the bars and the outlook and Elliott count already
    worked out for the chart. None on a history too short to say anything."""
    close = df["Close"].astype(float)
    if len(close) < 30:
        return None
    last = float(close.iloc[-1])
    ph = phase(close, interval)

    # --- where it is now ---
    now: list[str] = []
    changes = [f"{label} {_pct((last / then - 1) * 100)}"
               for span, label in CHANGES.get(interval, CHANGES["1d"]) if (then := _back(close, span))]
    if changes:
        now.append("Change: " + ", ".join(changes) + ".")
    rng_span, rng_label = RANGES.get(interval, RANGES["1d"])
    recent = df[df.index >= df.index[-1] - rng_span]
    hi, lo = float(recent["High"].max()), float(recent["Low"].min())
    if hi > lo:
        place = (last - lo) / (hi - lo)
        where = "near the top of" if place >= 0.8 else "near the bottom of" if place <= 0.2 else "in the middle of"
        now.append(f"Price is {where} its {rng_label} range: {_pct((last / hi - 1) * 100)} from the high of {_fmt(hi)}, "
                   f"{_pct((last / lo - 1) * 100)} from the low of {_fmt(lo)}.")
    if ph:
        now.append(f"{_pct((last / ph['mid'] - 1) * 100)} from its {ph['midN']}-{ph['bar']} average ({_fmt(ph['mid'])}) and "
                   f"{_pct((last / ph['long'] - 1) * 100)} from its {ph['longN']}-{ph['bar']} average ({_fmt(ph['long'])}), "
                   f"which is {ph['slope']}.")
    rsi = _rsi(close)
    if rsi is not None:
        # On EGX stocks the Track record found strength carried on and weakness didn't bounce, so the textbook
        # "overbought: expect a pullback" / "oversold: expect a bounce" readings aren't repeated here.
        mood = ("very strong momentum (past 70, the textbook overbought line; on EGX stocks such strength tended to carry on)"
                if rsi >= 70 else "strong momentum" if rsi >= 55 else "neutral momentum" if rsi > 45 else "weak momentum"
                if rsi > 30 else "oversold (on EGX stocks this tended to be followed by more weakness, not a bounce)")
        now.append(f"RSI {rsi:.0f}: {mood}.")

    # --- where it is heading ---
    views: list[dict] = []
    ahead: list[str] = []
    if ph:
        views.append({"name": "Long term", "dir": WORD[ph["direction"]], "text": ph["label"]})
    if outlook:
        s = outlook["score"]
        d = 1 if s >= 0.4 else -1 if s <= -0.4 else 0
        views.append({"name": f"Next {outlook['horizon'].split(' (')[0].removeprefix('next ')}", "dir": WORD[d], "text": outlook["bias"]})
        ahead.append(f"For the {outlook['horizon']} the chart leans {outlook['bias'].lower()}. "
                     f"Up: a close above {_fmt(outlook['resistance'])} opens the way to {_fmt(outlook['upTarget'])}. "
                     f"Down: a close below {_fmt(outlook['support'])} exposes {_fmt(outlook['downTarget'])}.")
    if waves:
        d = _elliott_direction(waves)
        views.append({"name": "Elliott wave", "dir": WORD[d],
                      "text": "count broken" if waves["read"] in ("broken", "turn")
                      else "a new move" if waves["wave"] == "new" else f"wave {waves['wave']}"})
        ahead.append("Elliott wave: " + _elliott_words(waves) + ".")
    if ph:
        lng = f"the {ph['longN']}-{ph['bar']} average ({_fmt(ph['long'])})"
        ahead.append({
            1: f"The long-term picture stays up while price holds above {lng}; a close below it would turn it.",
            -1: f"The long-term picture stays down until price closes back above {lng}.",
            0: f"A clear move away from {lng}, with that average turning to follow, would set the next trend.",
        }[ph["direction"]])

    head = (f"{ph['label']}: {ph['means']}. " if ph else "") + (_agreement(views) if len(views) >= 2 else "")
    return {
        "phase": ph and {k: ph[k] for k in ("key", "label", "tone")},
        "headline": head.strip(),
        "views": views,
        "now": now,
        "ahead": ahead,
    }
