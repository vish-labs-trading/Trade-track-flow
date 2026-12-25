"""Market-moving days: economic releases, early closes and holidays (New York time), each with an impact level.

Dates come from the official calendars:
  Fed:  federalreserve.gov FOMC calendar + the 2026-11-12 revised 2027 schedule (Oct 26-27, 2027 is a
        strategy-only meeting with no rate decision; the December 2027 meeting moved to Nov 16-17)  (2026-11-30)
  CPI and jobs: bls.gov release schedules (2026-11-30)
  PCE (Personal Income and Outlays) and national GDP: bea.gov release calendar (2026-12-23)
  PPI: bls.gov PPI release schedule (2026-12-23)
  Retail sales: census.gov advance monthly retail trade schedule (2026-12-23)
  Early closes and holidays: NYSE 2026-2028 holiday calendar
By rule, not a published list (check these when it matters):
  Jobless claims: every Thursday 8:30 AM, the Wednesday before when Thursday is a market holiday
  ISM manufacturing: first business day of the month, 10:00 AM; ISM services: third business day, 10:00 AM
  Fed minutes: three weeks after each rate decision, 2:00 PM
Impact: high (Fed, CPI, jobs, PCE, GDP, PPI) opens a no-new-plays window; medium (retail sales, ISM, Fed minutes)
only tags plays; low (jobless claims) is shown, nothing more.
Add or fix a date without touching code: trader/events.json, a list of {"date", "time", "kind", "label"}.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Optional

from tracker.clock import NY
from tracker.skills import TRADER, read_json

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")
RELEASE_KINDS = ("fed", "cpi", "jobs", "pce", "gdp", "ppi", "retail_sales", "ism", "fomc_minutes", "jobless_claims")
KINDS = RELEASE_KINDS + ("early_close", "holiday")
IMPACT = {"fed": "high", "cpi": "high", "jobs": "high", "pce": "high", "gdp": "high", "ppi": "high",
          "retail_sales": "medium", "ism": "medium", "fomc_minutes": "medium", "jobless_claims": "low",
          "early_close": "market", "holiday": "market"}
HIGH_IMPACT = tuple(k for k, v in IMPACT.items() if v == "high")
MEDIUM_IMPACT = tuple(k for k, v in IMPACT.items() if v == "medium")
RULE_FROM, RULE_TO = dt.date(2026, 12, 1), dt.date(2027, 12, 31)   # rule-based dates are made for this span
EARLY_CLOSE_TIME = "13:00"
EARLY_FLAT_BY = "12:55"
UPCOMING_DAYS = 7

_FED = ["2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15",
        "2027-11-17"]
_CPI = ["2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
        "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10", "2027-12-10"]
_JOBS = ["2026-12-04", "2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02", "2027-05-07", "2027-06-04",
         "2027-07-02", "2027-08-06", "2027-09-03", "2027-10-08", "2027-11-05", "2027-12-03"]
_PCE = ["2026-12-23", "2027-01-28", "2027-02-25", "2027-03-31", "2027-04-29", "2027-05-27", "2027-06-25",
        "2027-07-29", "2027-08-25", "2027-09-30", "2027-10-28", "2027-11-24", "2027-12-22"]
_GDP = {"2026-12-23": "Q3 GDP, third estimate", "2027-01-28": "Q4 GDP, first estimate",
        "2027-02-25": "Q4 GDP, second estimate", "2027-03-31": "Q4 GDP, third estimate",
        "2027-04-29": "Q1 GDP, first estimate", "2027-05-27": "Q1 GDP, second estimate",
        "2027-06-25": "Q1 GDP, third estimate", "2027-07-29": "Q2 GDP, first estimate",
        "2027-08-25": "Q2 GDP, second estimate", "2027-09-30": "Q2 GDP, third estimate",
        "2027-10-28": "Q3 GDP, first estimate", "2027-11-24": "Q3 GDP, second estimate",
        "2027-12-22": "Q3 GDP, third estimate"}
_PPI = ["2026-12-15", "2027-01-14", "2027-02-12", "2027-03-12", "2027-04-14", "2027-05-13", "2027-06-11",
        "2027-07-15", "2027-08-10", "2027-09-10", "2027-10-15", "2027-11-12", "2027-12-15"]
_RETAIL = ["2026-12-16", "2027-01-15", "2027-02-17", "2027-03-16", "2027-04-16", "2027-05-14", "2027-06-16",
           "2027-07-16", "2027-08-16", "2027-09-16", "2027-10-15", "2027-11-16", "2027-12-15"]
_EARLY = ["2026-11-27", "2026-12-24", "2027-11-26"]   # day after Thanksgiving and Christmas Eve, 1:00 PM
_HOLIDAYS = {"2026-11-26": "Thanksgiving", "2026-12-25": "Christmas", "2027-01-01": "New Year's Day", "2027-01-18": "Martin Luther King Jr. Day",
             "2027-02-15": "Washington's Birthday", "2027-03-26": "Good Friday", "2027-05-31": "Memorial Day",
             "2027-06-18": "Juneteenth (observed)", "2027-07-05": "Independence Day (observed)",
             "2027-09-06": "Labor Day", "2027-11-25": "Thanksgiving", "2027-12-24": "Christmas (observed)"}

def _business_days(year: int, month: int) -> list[dt.date]:
    d, out = dt.date(year, month, 1), []
    while d.month == month:
        if d.weekday() < 5 and d.isoformat() not in _HOLIDAYS:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def _months() -> list[tuple[int, int]]:
    y, m, out = RULE_FROM.year, RULE_FROM.month, []
    while (y, m) <= (RULE_TO.year, RULE_TO.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _claims() -> list[str]:
    """Thursdays (the Wednesday before when Thursday is a market holiday, as on Thanksgiving)."""
    d = RULE_FROM + dt.timedelta(days=(3 - RULE_FROM.weekday()) % 7)
    out = []
    while d <= RULE_TO:
        out.append((d - dt.timedelta(days=1) if d.isoformat() in _HOLIDAYS else d).isoformat())
        d += dt.timedelta(days=7)
    return out


def _rule_events() -> list[dict]:
    ism = []
    for y, m in _months():
        days = _business_days(y, m)
        ism += [{"date": days[0].isoformat(), "time": "10:00", "kind": "ism", "label": "ISM manufacturing 10:00 AM"},
                {"date": days[2].isoformat(), "time": "10:00", "kind": "ism", "label": "ISM services 10:00 AM"}]
    minutes = [{"date": (dt.date.fromisoformat(d) + dt.timedelta(days=21)).isoformat(), "time": "14:00",
                "kind": "fomc_minutes", "label": "Fed meeting minutes 2:00 PM"} for d in _FED]
    claims = [{"date": d, "time": "08:30", "kind": "jobless_claims", "label": "Weekly jobless claims 8:30 AM"}
              for d in _claims()]
    return ism + minutes + claims


BUILT_IN = sorted(
    [{"date": d, "time": "14:00", "kind": "fed", "label": "Fed rate decision 2:00 PM (press conference 2:30)"} for d in _FED]
    + [{"date": d, "time": "08:30", "kind": "pce", "label": "PCE inflation and spending 8:30 AM"} for d in _PCE]
    + [{"date": d, "time": "08:30", "kind": "gdp", "label": "%s 8:30 AM" % what} for d, what in _GDP.items()]
    + [{"date": d, "time": "08:30", "kind": "ppi", "label": "PPI producer prices 8:30 AM"} for d in _PPI]
    + [{"date": d, "time": "08:30", "kind": "retail_sales", "label": "Retail sales 8:30 AM"} for d in _RETAIL]
    + _rule_events()
    + [{"date": d, "time": "08:30", "kind": "cpi", "label": "CPI inflation report 8:30 AM"} for d in _CPI]
    + [{"date": d, "time": "08:30", "kind": "jobs", "label": "Jobs report 8:30 AM"} for d in _JOBS]
    + [{"date": d, "time": EARLY_CLOSE_TIME, "kind": "early_close", "label": "Early close: market shuts at 1:00 PM"}
       for d in _EARLY]
    + [{"date": d, "time": "00:00", "kind": "holiday", "label": "Market closed: %s" % name} for d, name in _HOLIDAYS.items()],
    key=lambda e: (e["date"], e["time"]))

WHY = {"fed": "Big swings around 2:00 PM; options IV drops right after.",
       "cpi": "The open can gap and whip; wait for the opening range.",
       "jobs": "The open can gap and whip; wait for the opening range.",
       "pce": "The Fed's preferred inflation gauge: the open can gap; wait for the opening range.",
       "gdp": "Can move the open; a big surprise sets the day's tone.",
       "ppi": "Inflation read a day or two around CPI: the open can gap.",
       "retail_sales": "Spending read: can nudge the open, rarely the whole day.",
       "ism": "Released 30 minutes after the open: a quick jolt at 10:00.",
       "fomc_minutes": "Can stir the last two hours; watch 2:00 PM.",
       "jobless_claims": "Weekly; usually small unless far from expectations.",
       "early_close": "Flat by 12:55, not 3:55.",
       "holiday": "No trading today."}


def _valid(e: object) -> Optional[dict]:
    """One of your own events from trader/events.json, or None if it doesn't look right."""
    if not isinstance(e, dict):
        return None
    d, t, k, label = e.get("date"), str(e.get("time") or "09:30"), e.get("kind"), str(e.get("label") or "")[:80]
    if not (isinstance(d, str) and DATE_RE.fullmatch(d) and TIME_RE.fullmatch(t) and k in KINDS and label):
        return None
    try:
        dt.date.fromisoformat(d)
    except ValueError:
        return None
    return {"date": d, "time": t.zfill(5), "kind": k, "label": label}


def all_events(extra: Optional[list] = None) -> list[dict]:
    """Built-in dates plus yours (trader/events.json); yours win on the same date and kind."""
    mine = extra if extra is not None else (read_json(TRADER / "events.json") or [])
    own = [v for v in (_valid(e) for e in (mine if isinstance(mine, list) else [])) if v]
    keys = {(e["date"], e["kind"]) for e in own}
    return sorted([e for e in BUILT_IN if (e["date"], e["kind"]) not in keys] + own, key=lambda e: (e["date"], e["time"]))


def on_day(day: str, events: Optional[list] = None) -> list[dict]:
    return [{**e, "why": WHY[e["kind"]], "impact": IMPACT[e["kind"]]}
            for e in (events if events is not None else all_events()) if e["date"] == day]


def upcoming(day: str, days: int = UPCOMING_DAYS, events: Optional[list] = None, skip_low: bool = False) -> list[dict]:
    """Events from `day` through the next `days` days, soonest first. skip_low leaves out the weekly
    low-impact ones (jobless claims), which would otherwise fill every short list."""
    start = dt.date.fromisoformat(day)
    end = (start + dt.timedelta(days=days)).isoformat()
    return [{**e, "why": WHY[e["kind"]], "impact": IMPACT[e["kind"]], "in_days": (dt.date.fromisoformat(e["date"]) - start).days}
            for e in (events if events is not None else all_events())
            if day <= e["date"] <= end and not (skip_low and IMPACT[e["kind"]] == "low")]


def next_hours(now: dt.datetime, hours: int = 24, events: Optional[list] = None) -> list[dict]:
    """Releases (and early closes) still ahead within the next `hours`, soonest first, with minutes to go."""
    end = now + dt.timedelta(hours=hours)
    out = []
    for e in (events if events is not None else _cached_events()):
        if e["kind"] == "holiday":
            continue
        h, m = (int(x) for x in e["time"].split(":"))
        d = dt.date.fromisoformat(e["date"])
        at = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=NY)
        if now <= at <= end:
            out.append({**e, "why": WHY[e["kind"]], "impact": IMPACT[e["kind"]],
                        "in_min": int((at - now).total_seconds() // 60)})
    return sorted(out, key=lambda e: e["in_min"])


def closed_all_day(day: str, events: Optional[list] = None) -> bool:
    return any(e["kind"] == "holiday" for e in on_day(day, events))


def close_time(day: str, events: Optional[list] = None) -> str:
    """When the market shuts that day: 13:00 on an early close, else 16:00."""
    return EARLY_CLOSE_TIME if any(e["kind"] == "early_close" for e in on_day(day, events)) else "16:00"


SESSION_OPEN_MIN = 9 * 60 + 30


def session_bounds(day: str, events: Optional[list] = None) -> Optional[tuple[int, int]]:
    """(open, close) minute of the regular session that day; None on a weekend or market holiday."""
    if dt.date.fromisoformat(day).weekday() >= 5 or closed_all_day(day, events):
        return None
    h, m = close_time(day, events).split(":")
    return SESSION_OPEN_MIN, int(h) * 60 + int(m)


def current() -> list[dict]:
    """All events as they are now, for scoring many paths against one calendar."""
    return _cached_events()


def tradable_points(points: list, events: Optional[list] = None) -> list:
    """The [[epoch_s, price], ...] points stamped inside a regular session (9:30 up to the close, 1:00 PM on an
    early-close day; none on weekends or holidays). Quotes outside it aren't prices anyone could trade at."""
    if not points:
        return []
    evs = events if events is not None else _cached_events()
    out = []
    span: tuple = (None, None, None)       # (day start epoch, day end epoch, (open_s, close_s) or None)
    for pt in points:
        e = float(pt[0])
        if not (span[0] is not None and span[0] <= e < span[1]):
            t = dt.datetime.fromtimestamp(e, NY)
            start = dt.datetime.combine(t.date(), dt.time(), NY)
            b = session_bounds(t.date().isoformat(), evs)
            day0 = start.timestamp()
            span = (day0, (start + dt.timedelta(days=1)).timestamp(),
                    (day0 + b[0] * 60, day0 + b[1] * 60) if b else None)
        if span[2] and span[2][0] <= e < span[2][1]:
            out.append(pt)
    return out


_EVENTS_CACHE: dict = {}


def _cached_events() -> list[dict]:
    """all_events(), re-read only when trader/events.json changes (paths are scored thousands of times a page)."""
    f = TRADER / "events.json"
    try:
        stamp = f.stat().st_mtime_ns
    except OSError:
        stamp = None
    hit = _EVENTS_CACHE.get("v")
    if hit and hit[0] == (str(f), stamp):
        return hit[1]
    evs = all_events()
    _EVENTS_CACHE["v"] = ((str(f), stamp), evs)
    return evs


def tradable(when: dt.datetime, events: Optional[list] = None) -> bool:
    """Is this moment inside a regular session?"""
    return bool(tradable_points([[when.timestamp(), 1]], events))


def flat_by(day: str, usual: str, events: Optional[list] = None) -> str:
    """Your flat-by time, pulled in to 12:55 on an early-close day."""
    return min(usual, EARLY_FLAT_BY) if close_time(day, events) == EARLY_CLOSE_TIME else usual
