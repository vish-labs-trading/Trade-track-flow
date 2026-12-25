"""The News page: headlines, SEC filings, big moves and upcoming earnings for the tickers you trade.

Reads the trader-news skill (Yahoo headline RSS + SEC 8-Ks + the move from yesterday's close) without
marking anything as seen, adds the market (SPY, QQQ) and each ticker's next earnings date from its
option chain, and caches the result for a few minutes so page refreshes don't hammer the feeds.
"""

from __future__ import annotations

import datetime as dt
import re
import time
from typing import Callable, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from tracker import monitor
from tracker.skills import TRADER, read_json, run_json, write_json

NY = ZoneInfo("America/New_York")
MARKET = ("SPY", "QQQ")
CACHE = TRADER / "cache" / "news-page.json"
CACHE_TTL_S = 300
SAVED_MAX_S = 24 * 3600    # an older saved copy is never shown while newer news is read
NEWS_TIMEOUT_S = 120        # slow feeds need over a minute; the page shows the saved copy meanwhile
HOURS = 72
MAX_TICKERS = 16
EARNINGS_SOON_DAYS = 14     # inside a weekly or next-month expiry: options price in the move, then IV crush
MAX_SUMMARY = 400
ALIASES = {"GOOGL": ("Google",), "GOOG": ("Google",), "META": ("Facebook", "Instagram"), "BRK.B": ("Berkshire",)}
NAME_NOISE = re.compile(r"(,?\s+(inc|corp|corporation|co|company|holdings|ltd|plc|n\.v|class [a-c])\.?)+$|\.com$", re.I)


def tickers(today: str) -> list[dict]:
    """[{symbol, source}] the page covers: what you hold, plan, focus and watch, then the market."""
    mine = monitor.board_symbols(today, monitor.positions(today))
    out = [{"symbol": s, "source": src} for s, src in mine][:MAX_TICKERS - len(MARKET)]
    have = {t["symbol"] for t in out}
    return out + [{"symbol": s, "source": "market"} for s in MARKET if s not in have]


def safe_link(url: object) -> Optional[str]:
    """Only plain http(s) links reach the page."""
    u = str(url or "").strip()
    return u if urlparse(u).scheme in ("http", "https") and urlparse(u).netloc else None


def _clean(item: dict) -> Optional[dict]:
    link = safe_link(item.get("link"))
    if not link or not item.get("title"):
        return None
    summary = str(item.get("summary") or "")
    summary = "" if summary.strip() == str(item["title"]).strip() else summary[:MAX_SUMMARY]
    return {"id": item.get("id") or link, "title": str(item["title"]), "summary": summary, "link": link,
            "source": item.get("source") or "", "kind": item.get("kind") or "headline", "time": item.get("time"),
            "tickers": sorted(set(item.get("touches") or [item.get("ticker")]) - {None}),
            "tags": list(item.get("tags") or []), "important": bool(item.get("important"))}


def next_earnings(quote: dict, now: dt.datetime) -> Optional[dt.datetime]:
    """The next earnings date in a Yahoo quote: earningsTimestampStart is the next one, earningsTimestamp
    can still be the last one."""
    stamps = [quote.get(k) for k in ("earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd")]
    future = [dt.datetime.fromtimestamp(s, NY) for s in stamps if isinstance(s, (int, float)) and s > now.timestamp() - 86400]
    return min(future) if future else None


def quotes(symbols: list[str], chain: Callable[[str], dict]) -> dict:
    """{symbol: Yahoo quote} from each stock's option chain (company name, earnings dates)."""
    out = {}
    for sym in symbols:
        if sym in MARKET:
            continue
        try:
            out[sym] = chain(sym).get("quote") or {}
        except Exception:  # noqa: BLE001 - one ticker's chain failing must not blank the page
            continue
    return out


def company_name(quote: dict) -> Optional[str]:
    """"Amazon.com, Inc." -> "Amazon", "NVIDIA Corporation" -> "NVIDIA"."""
    name = str(quote.get("shortName") or quote.get("longName") or "").strip()
    while name and NAME_NOISE.search(name):
        name = NAME_NOISE.sub("", name).strip()
    return name or None


def mention_patterns(symbol: str, quote: dict) -> re.Pattern:
    names = [n for n in (company_name(quote),) + ALIASES.get(symbol, ()) if n and len(n) >= 3]
    parts = [r"\b%s\b" % re.escape(symbol)] + [r"(?i:\b%s\b)" % re.escape(n) for n in names]
    return re.compile("|".join(parts))


def mark_relevant(items: list[dict], patterns: dict) -> list[dict]:
    """relevant = it names one of its stocks (Yahoo's per-ticker feed mixes in unrelated stories).
    Filings and market (SPY/QQQ) stories always count."""
    def hit(i: dict) -> bool:
        if i["kind"] != "headline" or any(t in MARKET for t in i["tickers"]):
            return True
        text = i["title"] + " " + i["summary"]
        return any(patterns[t].search(text) for t in i["tickers"] if t in patterns)
    return [{**i, "relevant": hit(i)} for i in items]


def earnings(qs: dict, now: dt.datetime) -> list[dict]:
    """[{symbol, date, days, estimate, soon}] for the stocks whose next report is known."""
    out = []
    for sym, quote in qs.items():
        when = next_earnings(quote, now)
        if not when:
            continue
        days = (when.date() - now.date()).days
        out.append({"symbol": sym, "date": when.isoformat(), "days": days,
                    "estimate": bool(quote.get("isEarningsDateEstimate")), "soon": 0 <= days <= EARNINGS_SOON_DAYS})
    return sorted(out, key=lambda e: e["date"])


def build(now: dt.datetime, fetch: Callable[[list[str]], Optional[dict]], chain: Callable[[str], dict]) -> dict:
    today = now.date().isoformat()
    covered = tickers(today)
    syms = [t["symbol"] for t in covered]
    raw = fetch(syms) or {}
    qs = quotes(syms, chain)
    patterns = {s: mention_patterns(s, qs.get(s, {})) for s in syms}
    items = mark_relevant([c for c in (_clean(i) for i in raw.get("items") or []) if c], patterns)
    items.sort(key=lambda i: i.get("time") or "", reverse=True)
    notes = [n for n in raw.get("notes") or [] if not any(n.endswith(" " + m) for m in MARKET)]  # ETFs file no 8-Ks
    if not raw:
        notes.append("The news feeds didn't answer. Try Refresh in a minute.")
    return {"built": now.isoformat(), "hours": HOURS, "tickers": covered, "items": items,
            "moves": raw.get("moves") or [], "earnings": earnings(qs, now), "notes": notes}


def _fetch_news(syms: list[str]) -> Optional[dict]:
    return run_json("news", ["--tickers"] + syms + ["--hours", str(HOURS), "--all", "--dry-run"], timeout=NEWS_TIMEOUT_S)


def _chain(sym: str) -> dict:
    from tracker import optchain
    return optchain.chain(sym)


def fresh() -> Optional[dict]:
    """The page read in the last few minutes, or None."""
    hit = read_json(CACHE) or {}
    if time.time() - hit.get("at", 0) < CACHE_TTL_S and hit.get("data"):
        return {**hit["data"], "cached": True}
    return None


def tried_lately() -> bool:
    """A refresh failed in the last few minutes (the saved copy was kept): don't ask again yet."""
    return time.time() - ((read_json(CACHE) or {}).get("tried") or 0) < CACHE_TTL_S


def _earnings_now(rows: list[dict], now: dt.datetime) -> list[dict]:
    """Saved earnings dates counted from today: a day may have passed since they were read."""
    out = []
    for e in rows:
        days = (dt.datetime.fromisoformat(e["date"]).astimezone(NY).date() - now.date()).days
        if days >= 0:
            out.append({**e, "days": days, "soon": days <= EARNINGS_SOON_DAYS})
    return out


def _too_old(when: Optional[str], now: dt.datetime) -> bool:
    """Past the page's 72 hours. A time that can't be read is left for the page to show as it does today."""
    try:
        return dt.datetime.fromisoformat(str(when)) < now - dt.timedelta(hours=HOURS)
    except (TypeError, ValueError):
        return False


def saved(now: dt.datetime) -> Optional[dict]:
    """The last good copy, to show while a newer one is read; None if it is over a day old or your stocks changed.
    Its price moves are left out: an old move must never look like today's. `built` says when it was read."""
    hit = read_json(CACHE) or {}
    data, age = hit.get("data"), time.time() - hit.get("at", 0)
    if not data or not 0 <= age < SAVED_MAX_S:
        return None
    if {t["symbol"] for t in data["tickers"]} != {t["symbol"] for t in tickers(now.date().isoformat())}:
        return None
    items = [i for i in data["items"] if not _too_old(i.get("time"), now)]
    return {**data, "items": items, "moves": [], "earnings": _earnings_now(data["earnings"], now),
            "cached": True, "saved": True}


def page(now: dt.datetime, refresh: bool = False) -> dict:
    hit = read_json(CACHE) or {}
    recent = None if refresh else fresh()
    if recent:
        return recent
    data = build(now, _fetch_news, _chain)
    if hit.get("data") and not data["items"] and not data["moves"] and data["notes"]:
        write_json(CACHE, {**hit, "tried": time.time()})   # nothing answered: keep the last good copy, with its age
        return saved(now) or {**data, "cached": False}
    write_json(CACHE, {"at": time.time(), "data": data})
    return {**data, "cached": False}
