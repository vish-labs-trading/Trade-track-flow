"""The index lean across the day: replays the lean rules (tradectx.RULES) on SPY's and QQQ's completed 5-minute
bars after the opening range, and records each change with a one-line read naming the rule that fired.

Pure functions over bar rows, plus one loader for the page. Information only: the lean never changes a signal.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Optional

from tracker import bars, clock, events, freshness
from tracker.signals import BAR_MIN, CLOSE_MIN, OPEN_MIN, bar_min, opening_range, vwap_series
from tracker.tradectx import lean_from_sides

log = logging.getLogger(__name__)

INDEXES = ("SPY", "QQQ")
CACHE_S = 60
SOURCE = "Yahoo 5-minute bars (delayed)"
_cache: dict = {}


def _hm(m: int) -> str:
    return "%d:%02d" % (m // 60, m % 60)


def day_bars(rows: list[dict], day: str) -> list[dict]:
    """Regular-hours bars of one day, up to that day's close (1:00 PM on an early close; the closing print left out)."""
    end = min(CLOSE_MIN, _close_min(day))
    return [r for r in rows if r["t"][:10] == day and OPEN_MIN <= bar_min(r) < end]


def sides(rows: list[dict], or_minutes: int, now_min: Optional[int] = None) -> dict:
    """{minute the bar closed: (close, up / down / mixed)} for every completed bar after the range is set."""
    rng = opening_range(rows, or_minutes)
    if not rng:
        return {}
    vw = vwap_series(rows)
    out = {}
    for b, v in zip(rows, vw):
        end = bar_min(b) + BAR_MIN
        if end <= OPEN_MIN + or_minutes or (now_min is not None and end > now_min):
            continue
        c = b["close"]
        side = "up" if c > v and c > rng["high"] else "down" if c < v and c < rng["low"] else "mixed"
        out[end] = (round(c, 2), side)
    return out


def _read(m: int, lean: dict) -> str:
    word = {"calls": "Calls", "puts": "Puts", "neither": "Neither"}[lean["lean"]]
    extra = " (half weight)" if lean["weight"] == "half" else " · sit aside" if lean["posture"] == "sit_aside" else ""
    return "%s · %s%s · %s" % (_hm(m), word, extra, lean["rule"])


def timeline(spy: list[dict], qqq: list[dict], or_minutes: int, now_min: Optional[int] = None) -> dict:
    """The lean at each completed bar, its segments, and the changes with their reads (oldest first)."""
    a, b = sides(spy, or_minutes, now_min), sides(qqq, or_minutes, now_min)
    minutes = sorted(set(a) & set(b))
    points, segments, changes = [], [], []
    for m in minutes:
        lean = lean_from_sides(a[m][1], b[m][1])
        key = (lean["lean"], lean["weight"], lean["posture"])
        points.append({"m": m, "spy": a[m][0], "qqq": b[m][0], "lean": lean["lean"], "weight": lean["weight"]})
        if not segments or segments[-1]["key"] != key:
            if segments:
                segments[-1]["end"] = m
            segments.append({"key": key, "start": m, "end": m, "lean": lean["lean"], "weight": lean["weight"],
                             "posture": lean["posture"]})
            changes.append({"m": m, "time": _hm(m), **lean, "read": _read(m, lean)})
        else:
            segments[-1]["end"] = m
    for s in segments:
        del s["key"]
    spy_line = [{"m": bar_min(r) + BAR_MIN, "close": round(r["close"], 2)} for r in spy
                if now_min is None or bar_min(r) + BAR_MIN <= now_min]
    rng = opening_range(spy, or_minutes)
    return {"points": points, "segments": segments, "changes": changes, "spy": spy_line,
            "or_end": _hm(OPEN_MIN + or_minutes), "spy_range": rng,
            "now": changes[-1] if changes else None}


def _close_min(day: str) -> int:
    h, m = events.close_time(day).split(":")
    return int(h) * 60 + int(m)


def _session_day(now: dt.datetime, rows: list[dict]) -> Optional[str]:
    """Today if it has bars, else the latest day in the rows (weekends and holidays show the last session)."""
    days = sorted({r["t"][:10] for r in rows if OPEN_MIN <= bar_min(r) < CLOSE_MIN})
    today = now.date().isoformat()
    return today if today in days else (days[-1] if days else None)


def page(or_minutes: int, now: Optional[dt.datetime] = None, load=bars.intraday) -> dict:
    """The lean timeline for today (or the last session), cached CACHE_S."""
    now = now or clock.now_ny()
    hit = _cache.get("v")
    if hit and time.time() - hit[0] < CACHE_S and hit[1].get("asked") == now.date().isoformat():
        return hit[1]
    try:
        raw = {s: load(s, now.date().isoformat()) for s in INDEXES}
    except bars.BarsError as e:
        log.warning("lean: %s", e)
        return {"error": "Couldn't read SPY / QQQ bars right now.", "freshness": freshness.stamp(SOURCE, None, now, 0, delayed=True)}
    day = _session_day(now, raw["SPY"])
    if not day:
        return {"error": "No SPY bars yet.", "freshness": freshness.stamp(SOURCE, None, now, 0, delayed=True)}
    live = day == now.date().isoformat()
    now_min = now.hour * 60 + now.minute if live else None
    out = timeline(day_bars(raw["SPY"], day), day_bars(raw["QQQ"], day), or_minutes, now_min)
    last = out["points"][-1]["m"] if out["points"] else None
    as_of = (dt.datetime.combine(dt.date.fromisoformat(day), dt.time(last // 60, last % 60), clock.NY)
             if last is not None else None)
    shut = now.hour * 60 + now.minute >= _close_min(day)
    state = freshness.stamp(SOURCE, as_of, now, 10 * 60, delayed=True,
                            reason=freshness.CLOSED_REASON if shut else None) if live else \
        freshness.stamp(SOURCE, as_of, now, 0, delayed=True, reason=freshness.CLOSED_REASON)
    from tracker import playfilters, tape
    tape_min = now_min if now_min is not None else _close_min(day)
    news = playfilters.news(events.on_day(day), tape_min) if live else None
    out = {**out, "tape": tape.state(out["changes"], tape_min, news),
           "day": day, "live": live, "asked": now.date().isoformat(), "or_minutes": or_minutes,
           "early_close": events.close_time(day) != "16:00", "freshness": state}
    _cache["v"] = (time.time(), out)
    return out
