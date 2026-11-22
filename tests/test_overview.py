"""Where it stands: the trend phase, whether the views agree, the facts of now and the paths ahead (no network)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app import overview as ov


def bars(*legs, n: int = 20) -> pd.DataFrame:
    """Daily bars whose close runs through the given prices, `n` bars a leg (pass (price, bars) to set a leg's length)."""
    pts = [x if isinstance(x, tuple) else (x, n) for x in legs]
    close = np.concatenate([np.linspace(a[0], b[0], b[1], endpoint=False) for a, b in zip(pts, pts[1:])] + [[pts[-1][0]]])
    idx = pd.bdate_range("2024-01-01", periods=len(close))
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99, "Close": close, "Volume": 1e6}, index=idx)


@pytest.mark.parametrize("df, key", [
    (bars(100, (200, 300)), "uptrend"),
    (bars(100, (200, 280), (180, 15)), "pullback"),                       # still above the rising 200, below the 50
    (bars(100, (200, 280), (140, 20)), "weakening"),                      # fell under the 200 while it still rises
    (bars(200, (100, 300)), "downtrend"),
    (bars(200, (100, 280), (115, 15)), "rebound"),                        # bounced above the 50, still under the falling 200
    (bars(200, (100, 280), (160, 20)), "recovering"),                     # back above the falling 200
    (bars(100, (101, 300)), "sideways"),                                  # the 200 barely moves
])
def test_phase(df, key):
    assert ov.phase(df["Close"], "1d")["key"] == key


def test_no_phase_on_a_history_shorter_than_the_long_average():
    assert ov.phase(bars(100, (150, 150))["Close"], "1d") is None
    assert ov.phase(bars(100, (150, 60))["Close"], "1wk")["key"] == "uptrend"   # weekly bars use a 40-week average


def test_price_between_its_averages_is_sideways_and_says_why():
    p = ov.phase(bars(100, (200, 200), (140, 60), (160, 10))["Close"], "1d")     # under the rising 200, back over the 50
    assert (p["key"], p["slope"], p["label"]) == ("between", "rising", "Sideways")
    assert "between its mid- and long-term averages" in p["means"]


def views(*dirs):
    return [{"name": n, "dir": d} for n, d in zip(("Long term", "Next week", "Elliott wave"), dirs)]


@pytest.mark.parametrize("dirs, says", [
    (("up", "up", "up"), "Long term, next week and Elliott wave all point up."),
    (("down", "down", "down"), "all point down."),
    (("up", "up", "flat"), "Mostly up: long term and next week point up, the rest show no direction."),
    (("flat", "flat", "up"), "Leaning up at most: only Elliott wave points up."),
    (("flat", "down", "flat"), "Leaning down at most: only next week points down."),
    (("up", "down", "down"), "Mixed: long term points up, next week and Elliott wave down."),
    (("flat", "flat", "flat"), "no clear direction"),
])
def test_agreement(dirs, says):
    assert says in ov._agreement(views(*dirs))


OUTLOOK = {"score": 1.4, "bias": "Bullish", "horizon": "next week (≈5 sessions)", "resistance": 205.0, "support": 190.0,
           "upTarget": 220.0, "downTarget": 180.0}
WAVES = {"direction": "up", "wave": "3", "read": "early", "target": 230.0, "invalidation": 170.0,
         "channel": {"aim": 225.0}}


def test_a_rising_stock_with_everything_agreeing():
    v = ov.overview(bars(100, (200, 300)), "1d", OUTLOOK, WAVES)
    assert v["phase"] == {"key": "uptrend", "label": "Uptrend", "tone": "good"}
    assert v["headline"].startswith("Uptrend: price is above its rising")
    assert v["headline"].endswith("Long term, next week and Elliott wave all point up.")
    assert [(x["name"], x["dir"], x["text"]) for x in v["views"]] == [
        ("Long term", "up", "Uptrend"), ("Next week", "up", "Bullish"), ("Elliott wave", "up", "wave 3")]
    now = " ".join(v["now"])
    assert "Change: 1 month +" in now and "1 year +" in now and "near the top of its 1-year range" in now
    assert "from its 200-day average" in now and "which is rising" in now and "RSI" in now
    ahead = " ".join(v["ahead"])
    assert "close above 205.00 opens the way to 220.00" in ahead and "below 190.00 exposes 180.00" in ahead
    assert "wave 3 of a rise, usually ending near 230.00" in ahead and "channel line is near 225.00" in ahead
    assert "stays up while price holds above the 200-day average" in ahead


def test_a_correction_wave_points_against_its_count():
    falling = dict(WAVES, wave="A", read="corrective")
    v = ov.overview(bars(100, (200, 300)), "1d", dict(OUTLOOK, score=0.0, bias="Neutral"), falling)
    assert [x["dir"] for x in v["views"]] == ["up", "flat", "down"]
    assert "Mixed: long term points up, Elliott wave down." in v["headline"]


def test_changes_go_back_by_calendar_not_bar_count():
    df = bars(100, (200, 250))                                                      # 251 weekdays: just under a calendar year
    assert "1 year" not in ov.overview(df, "1d", None, None)["now"][0]
    df = bars(100, (200, 262))                                                      # a little over a year
    first = ov.overview(df, "1d", None, None)["now"][0]
    assert "1 year +" in first


def test_a_broken_count_points_nowhere():
    v = ov.overview(bars(100, (200, 300)), "1d", None, dict(WAVES, read="broken"))
    assert v["views"][-1] == {"name": "Elliott wave", "dir": "flat", "text": "count broken"}
    assert "broke at 170.00" in v["ahead"][0]


def test_short_history_still_describes_now_without_a_phase():
    v = ov.overview(bars(100, (120, 60)), "1d", None, None)
    assert v["phase"] is None and v["views"] == [] and v["ahead"] == []
    assert v["now"][0].startswith("Change: 1 month +") and "1 year" not in v["now"][0]
    assert ov.overview(bars(100, (120, 20)), "1d", None, None) is None
