"""Daily and 5-minute bars. Yahoo's free chart endpoint first: its highs and lows match what brokers
show. London Strategic Edge (tracker/lse.py, when a key is saved) is the backup when Yahoo fails,
and the source for 5-minute history older than Yahoo's ~60 days. The trader-* skills reach LSE through
tracker/lse_yahoo.py.

Yahoo is unofficial and delayed. Cached per symbol per day under trader/cache/ so a scorecard doesn't
re-download anything. Used only to score past calls, never to time an order.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional
from zoneinfo import ZoneInfo

from tracker import netguard, safeurl
from tracker import lse
from tracker.skills import TRADER, read_json, write_json

NY = ZoneInfo("America/New_York")
URL = "https://query2.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
HEADERS = {"User-Agent": "trader-tracker/1.0"}
PAUSE_S = 0.5
LIVE_TTL_S = 55  # the app refreshes signals every minute
TIMEOUT_S = 20
SYMBOL_RE = re.compile(r"[A-Z]{1,5}(\.[A-Z])?")
INDEXES = frozenset({"^VIX"})  # index symbols allowed besides stock tickers (daily bars only)
OPEN_MINUTE = 9 * 60 + 30  # a pre-market post is measured from the previous close
RANGE_DAYS = {"5d": 7, "60d": 90, "1y": 366}  # calendar days back that cover Yahoo's trading-day ranges
YAHOO_5M_DAYS = 55  # Yahoo keeps ~60 days of 5-minute bars; older dates come from LSE
HISTORY_LOOKBACK_DAYS = 10  # calendar days fetched before an old date
_refusal_lock = threading.Lock()
last_source = {"name": "yahoo", "error": None}


class BarsError(RuntimeError):
    pass


# Indexes you type without the caret. Yahoo files their charts and options under "^NDX", "^SPX"...;
# everywhere else in the app they keep the plain name.
YAHOO_INDEX = {"SPX": "^SPX", "NDX": "^NDX", "RUT": "^RUT", "XSP": "^XSP", "VIX": "^VIX"}
_FROM_YAHOO = {v: k for k, v in YAHOO_INDEX.items() if k != "VIX"}  # ^VIX stays ^VIX for the VIX chip


def yahoo_symbol(symbol: str) -> str:
    """The name Yahoo knows a ticker by: NDX -> ^NDX, BRK.B -> BRK-B."""
    return YAHOO_INDEX.get(symbol) or symbol.replace(".", "-")


def from_yahoo(symbol: str) -> str:
    """Back from Yahoo's name to ours (^NDX -> NDX)."""
    return _FROM_YAHOO.get(symbol, symbol)


def valid(symbol: str) -> bool:
    return bool(SYMBOL_RE.fullmatch(symbol)) or symbol in INDEXES


def _fetch(symbol: str, rng: str, interval: str, prepost: bool = False) -> dict:
    if not valid(symbol):
        raise BarsError("bad ticker %r" % symbol)
    url = URL % (urllib.parse.quote(yahoo_symbol(symbol)), rng, interval) + ("&includePrePost=true" if prepost else "")
    try:
        netguard.check(symbol)
    except netguard.Cooling as e:
        raise BarsError(str(e))
    for attempt in range(2):
        try:
            req = urllib.request.Request(safeurl.check(url), headers=HEADERS)
            with safeurl.urlopen(req, timeout=TIMEOUT_S) as resp:
                doc = json.load(resp)
            netguard.ok()
            return doc
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt == 0:
                time.sleep(5)
                continue
            if e.code in netguard.PUSHBACK_CODES:
                with _refusal_lock:   # several reads refused at the same moment are one refusal: back off once
                    if not netguard.status()["cooling"]:
                        netguard.pushed_back(e.code)
            raise BarsError("Yahoo answered %s for %s" % (e.code, symbol))
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise BarsError("could not read %s from Yahoo: %s" % (symbol, e))
    raise BarsError("Yahoo kept refusing %s" % symbol)


def _rows(doc: dict) -> list[dict]:
    try:
        res = doc["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        stamps = res["timestamp"]
    except (KeyError, IndexError, TypeError):
        return []
    rows = []
    for i, ts in enumerate(stamps):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        t = dt.datetime.fromtimestamp(ts, NY)
        vol = (q.get("volume") or [None] * len(stamps))[i]
        rows.append({"t": t.isoformat(timespec="minutes"), "date": t.date().isoformat(),
                     "open": round(o, 4), "high": round(h, 4), "low": round(l, 4), "close": round(c, 4),
                     "volume": int(vol or 0)})
    return rows


def _from_lse(symbol: str, rng: str, interval: str) -> list[dict]:
    today = dt.datetime.now(NY).date()
    start = today - dt.timedelta(days=RANGE_DAYS[rng])
    if interval == "1d":  # built from regular-session 30-minute bars: see lse.daily_from_intraday
        return lse.daily_from_intraday(lse.to_intraday(lse.candles(symbol, "30m", start, today)))
    return lse.to_intraday(lse.candles(symbol, interval, start, today))


def _load(symbol: str, rng: str, interval: str) -> list[dict]:
    """Yahoo first (its bars match what brokers show); LSE only when Yahoo fails or comes back empty."""
    if not valid(symbol):
        raise BarsError("bad ticker %r" % symbol)
    try:
        rows = _rows(_fetch(symbol, rng, interval))
        if rows:
            last_source.update(name="yahoo", error=None)
            return rows
        problem, yahoo_failed = "Yahoo had no %s bars for %s" % (interval, symbol), False
    except BarsError as e:
        problem, yahoo_failed = str(e), True
    if not lse.enabled():
        last_source.update(name="yahoo", error=problem)
        if yahoo_failed:
            raise BarsError(problem)
        return []
    try:
        rows = _from_lse(symbol, rng, interval)
    except lse.LSEError as e:
        last_source.update(name="yahoo", error="%s; LSE backup: %s" % (problem, e))
        if yahoo_failed:
            raise BarsError("%s; LSE backup also failed: %s" % (problem, e))
        return []
    last_source.update(name="lse", error=problem)
    return rows


def _old_day(symbol: str, date: str) -> list[dict]:
    """5-minute bars for a date older than Yahoo keeps, from LSE: that day plus the days before it
    (prior close, relative volume). Past days don't change, so the file is kept."""
    if not SYMBOL_RE.fullmatch(symbol):
        raise BarsError("bad ticker %r" % symbol)
    if not lse.enabled():
        raise BarsError("Yahoo keeps about 60 days of 5-minute bars; for %s save an LSE key "
                        "(python3 track.py lse key)" % date)
    path = TRADER / "cache" / ("%s-5m-%s-lse.json" % (symbol, date))
    hit = read_json(path)
    if hit is not None:
        return hit
    day = dt.date.fromisoformat(date)
    try:
        rows = lse.to_intraday(lse.candles(symbol, "5m", day - dt.timedelta(days=HISTORY_LOOKBACK_DAYS), day))
    except lse.LSEError as e:
        raise BarsError("LSE history for %s on %s: %s" % (symbol, date, e))
    last_source.update(name="lse", error=None)
    write_json(path, rows)
    return rows


def _is_old(date: str) -> bool:
    return (dt.datetime.now(NY).date() - dt.date.fromisoformat(date)).days > YAHOO_5M_DAYS


def _cached(symbol: str, rng: str, interval: str, tag: str = "") -> list[dict]:
    today = dt.datetime.now(NY).date().isoformat()
    path = TRADER / "cache" / ("%s-%s-%s.json" % (symbol, tag or interval, today))
    hit = read_json(path)
    if hit is not None:
        return hit
    rows = _load(symbol, rng, interval)
    time.sleep(PAUSE_S)
    write_json(path, rows)
    return rows


def session_5m(symbol: str) -> list[dict]:
    """Today's 5-minute candles from 4:00 ET, pre-market included (the latest session when the market is shut).
    Read fresh each call; the caller caches."""
    return _rows(_fetch(symbol, "1d", "5m", prepost=True))


def intraday(symbol: str, date: str) -> list[dict]:
    """5-minute bars with volume around that day: the last 5 days live (refreshed every LIVE_TTL_S),
    the last 60 days, cached for the day, when replaying a recent date, or LSE history for older dates."""
    today = dt.datetime.now(NY).date().isoformat()
    if date != today and _is_old(date):
        return _old_day(symbol, date)
    if date != today:
        return _cached(symbol, "60d", "5m", tag="5mv")
    path = TRADER / "cache" / ("%s-5m-live.json" % symbol)
    hit = read_json(path) or {}
    if hit.get("date") == today and time.time() - hit.get("at", 0) < LIVE_TTL_S:
        return hit["rows"]
    rows = _load(symbol, "5d", "5m")
    write_json(path, {"date": today, "at": time.time(), "rows": rows})
    return rows


def live_daily(symbol: str) -> list[dict]:
    """Daily bars whose last row is today so far, refreshed every LIVE_TTL_S (for a live VIX level)."""
    today = dt.datetime.now(NY).date().isoformat()
    path = TRADER / "cache" / ("%s-1d-live.json" % symbol)
    hit = read_json(path) or {}
    if hit.get("date") == today and time.time() - hit.get("at", 0) < LIVE_TTL_S:
        return hit["rows"]
    rows = _load(symbol, "5d", "1d")
    write_json(path, {"date": today, "at": time.time(), "rows": rows})
    return rows


def daily(symbol: str) -> list[dict]:
    return _cached(symbol, "1y", "1d")


def price_at(symbol: str, when_iso: str) -> Optional[float]:
    """Open of the 5-minute bar holding that moment (Yahoo ~60 days, LSE before that), else that day's close."""
    when = dt.datetime.fromisoformat(when_iso)
    recent = dt.datetime.now(NY) - when < dt.timedelta(days=58)
    if recent or lse.enabled():
        if recent:
            source = _cached(symbol, "60d", "5m")
        else:
            try:
                source = _old_day(symbol, when.date().isoformat())
            except BarsError:
                source = []  # LSE refused: fall through to that day's close below
        bars = [b for b in source if b["t"] <= when.isoformat(timespec="minutes")]
        if bars and bars[-1]["date"] == when.date().isoformat():
            return round(bars[-1]["open"], 2)  # the open of the bar holding that minute: no look-ahead
    cut = when.date().isoformat()
    before_open = when.hour * 60 + when.minute < OPEN_MINUTE
    day = [b for b in daily(symbol) if (b["date"] < cut if before_open else b["date"] <= cut)]
    return round(day[-1]["close"], 2) if day else None
