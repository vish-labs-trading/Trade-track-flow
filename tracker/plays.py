"""Plays: option alerts and how they did afterwards. Pure math and the plays file; no network here.

A play is one option contract flagged at one moment (from the options flow, or typed in by you, for example an
alert another service posted). From that moment its price, the middle of bid and ask, is sampled every minute,
and the page shows what happened next:

    entry      the bid-ask midpoint when the play was flagged
    peak       the highest midpoint since, as a % over the entry, and when
    low        the lowest midpoint BEFORE that peak (how much heat you had to sit through)
    milestones +25% / +50% / +100%: the first time each was reached, and whether that came before the stop
    ratio      peak gain / drawdown before the peak (8x = it ran 8 times further than it dipped)

Peak is not a trade result: nobody sells the exact top. The stats say how many plays crossed the stop
before they peaked, so the hit rates aren't flattering. Information only; nothing here trades.

trader/plays.json: {"plays": [ {id, symbol, kind, strike, expiry, contract, alert_at, entry, path: [[epoch_s, mid]], ...} ]}
"""

from __future__ import annotations

import calendar
import datetime as dt
import math
import re
import secrets
from typing import Callable, Optional

from tracker import clock, events
from tracker.skills import TRADER, read_json, write_json

NY = clock.NY
FILE = TRADER / "plays.json"
MILESTONES = (25, 50, 100)
DEFAULT_STOP_PCT = 15.0
HOLDING_MIN_PCT = 25.0        # "holding" needs at least this gain at the peak...
HOLDING_MAX_GIVEBACK = 0.35   # ...and no more than this share of the gain given back since
FADING_GIVEBACK = 0.5
MAX_POINTS = 2400             # about six sessions of one point a minute
MAX_GAP_MIN = 10              # a play with a longer gap in its price record is marked and left out of hit rates
KEEP_DAYS = 45
MAX_OPEN = 60                 # plays tracked at once; the collector reads one chain per symbol+expiry
FOLLOW_MIN_PLAYS = 5          # fewer finished plays than this: no "past plays" line
SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
ID_RE = re.compile(r"^[0-9a-f]{8}$")
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}


class PlayError(ValueError):
    pass


# ---------------------------------------------------------------- contract names and prices

def occ(symbol: str, expiry: str, kind: str, strike: float) -> str:
    """INTC 2026-12-04 call 61 -> INTC261204C00061000 (the OCC name brokers use)."""
    d = dt.date.fromisoformat(expiry)
    return "%s%s%s%08d" % (symbol, d.strftime("%y%m%d"), "C" if kind == "call" else "P", round(strike * 1000))


def label(p: dict) -> str:
    """INTC 61C · Dec 4"""
    d = dt.date.fromisoformat(p["expiry"])
    return "%s %g%s · %s %d" % (p["symbol"], p["strike"], "C" if p["kind"] == "call" else "P", d.strftime("%b"), d.day)


def expiry_ts(expiry: str) -> int:
    """Yahoo names an expiration by midnight UTC of that day."""
    return calendar.timegm(dt.date.fromisoformat(expiry).timetuple())


def expiry_date(ts: int) -> str:
    return dt.datetime.fromtimestamp(int(ts), dt.timezone.utc).date().isoformat()


def mid(row: dict) -> Optional[float]:
    """Middle of bid and ask; the last trade only when one side of the quote is missing."""
    bid, ask, last = (float(row.get(k) or 0) for k in ("bid", "ask", "lastPrice"))
    if bid > 0 and ask >= bid:
        return round((bid + ask) / 2, 4)
    return round(last, 4) if last > 0 else None


def chain_row(chain: dict, kind: str, strike: float) -> Optional[dict]:
    for row in chain.get(kind + "s") or []:
        if abs(float(row.get("strike") or 0) - strike) < 1e-6:
            return row
    return None


def dte(expiry: str, day: dt.date) -> int:
    return (dt.date.fromisoformat(expiry) - day).days


def style(expiry: str, day: dt.date) -> str:
    """Day · 0D for same-day expiries, Swing · 2D when there are days left to hold it."""
    n = dte(expiry, day)
    return "Day · 0D" if n <= 0 else "Swing · %dD" % n


# ---------------------------------------------------------------- typed-in plays

def parse(text: object, today: dt.date) -> dict:
    """'INTC 61C 12/4 @0.98', 'spy 711p 0dte', 'MRVL 155 call dec 5' -> {symbol, kind, strike, expiry|None, entry|None}.
    No date means the nearest expiration (filled in from the chain)."""
    words = [w for w in re.split(r"[\s,]+", str(text or "").strip()) if w][:12]
    if len(words) < 2:
        raise PlayError("type the ticker and strike, like INTC 61C 12/4")
    sym = words[0].upper().lstrip("$")
    if not SYMBOL_RE.fullmatch(sym):
        raise PlayError("%r isn't a ticker" % words[0][:12])
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([cCpP])?", words[1])
    if not m:
        raise PlayError("strike should look like 61C or 711P")
    strike, kind, rest = float(m.group(1)), {"c": "call", "p": "put"}.get((m.group(2) or "").lower()), words[2:]
    if not kind and rest and rest[0].lower() in ("c", "p", "call", "calls", "put", "puts"):
        kind, rest = ("call" if rest[0].lower().startswith("c") else "put"), rest[1:]
    if not kind:
        raise PlayError("say call or put: 61C or 61P")
    entry, dates = None, []
    for i, w in enumerate(rest):
        if w.startswith("@"):
            entry = _price(w[1:] or (rest[i + 1] if i + 1 < len(rest) else ""))
        elif w.lower() not in ("exp", "expiring", "for", "at"):
            dates.append(w)
    return {"symbol": sym, "kind": kind, "strike": strike, "expiry": _date(dates, today), "entry": entry}


def _price(v: object) -> float:
    try:
        x = float(str(v).lstrip("$"))
    except ValueError:
        raise PlayError("entry price should look like @0.98")
    if not 0.01 <= x <= 5000:
        raise PlayError("entry price is out of range")
    return x


def _date(words: list[str], today: dt.date) -> Optional[str]:
    if not words:
        return None
    w = words[0].lower()
    if w in ("0dte", "today"):
        return today.isoformat()
    if words[0].startswith("@"):
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w):
            d = dt.date.fromisoformat(w)
        elif re.fullmatch(r"\d{1,2}/\d{1,2}(/\d{2,4})?", w):
            parts = [int(x) for x in w.split("/")]
            year = parts[2] + (2000 if parts[2] < 100 else 0) if len(parts) == 3 else today.year
            d = dt.date(year, parts[0], parts[1])
        elif w[:3] in MONTHS and len(words) > 1 and words[1].isdigit():
            d = dt.date(today.year, MONTHS[w[:3]], int(words[1]))
        else:
            raise PlayError("date should look like 12/4, Dec 4 or 2026-12-04")
    except ValueError:
        raise PlayError("that date doesn't exist")
    if d < today and len(words[0].split("/")) < 3 and not re.fullmatch(r"\d{4}-.*", w):
        d = d.replace(year=d.year + 1)   # "1/9" typed in December means next January
    if d < today:
        raise PlayError("that expiration has passed")
    return d.isoformat()


# ---------------------------------------------------------------- the outcome of one play

def _hm(epoch_s: float) -> str:
    return dt.datetime.fromtimestamp(epoch_s, NY).strftime("%H:%M")


def _pct(px: float, entry: float) -> float:
    return round((px / entry - 1) * 100, 1)


def outcome(p: dict, stop_pct: float = DEFAULT_STOP_PCT, milestones: tuple = MILESTONES,
            calendar: Optional[list] = None) -> dict:
    """Now / peak / low before peak / milestones / time to peak / ratio / stop-first, from the price path.
    milestones: the gains to mark (+25/+50/+100 for plays; your sell-ladder steps for your own trades).
    calendar: the market events to use (today's list when left out). Reads only entry, alert_ts and path from the
    play; tracker/playscores.py remembers scores by exactly those, so a new input here must join its key."""
    entry, start = float(p["entry"]), float(p["alert_ts"])
    # only prices stamped inside a regular session count: after-hours quotes (and expired contracts) are not peaks
    path = [(float(t), float(px)) for t, px in events.tradable_points(p.get("path") or [], calendar) if float(t) >= start and px]
    last_tradable = path[-1][0] if path else None
    if not path:
        path = [(start, entry)]
    now_t, now_px = path[-1]
    peak_t, peak_px = max(path, key=lambda tp: (tp[1], -tp[0]))   # the first time the top was hit
    if peak_px < entry:
        peak_t, peak_px = start, entry
    before = [tp for tp in path if tp[0] <= peak_t] or [(start, entry)]
    low_t, low_px = min(before, key=lambda tp: (tp[1], tp[0]))
    low_px = min(low_px, entry)
    stop_px = entry * (1 - stop_pct / 100)
    stop_t = next((t for t, px in path if px <= stop_px), None)
    stones = []
    for m in milestones:
        target = entry * (1 + m / 100)
        hit = next(((t, px) for t, px in path if px >= target), None)
        stones.append({"pct": m, "price": round(target, 2), "reached": bool(hit),
                       "at": _hm(hit[0]) if hit else None, "after_min": round((hit[0] - start) / 60) if hit else None,
                       "before_stop": bool(hit) and (stop_t is None or hit[0] < stop_t)})
    # over the whole record, not just up to the peak: a peak-based window would only ever drop late winners
    gap = max_gap_min([(start, entry)] + path)
    gain, dip = peak_px - entry, entry - low_px
    giveback = (peak_px - now_px) / gain if gain > 0 else 0.0
    return {
        "entry": round(entry, 4), "now": round(now_px, 4), "now_pct": _pct(now_px, entry), "now_at": _hm(now_t),
        "peak": round(peak_px, 4), "peak_pct": _pct(peak_px, entry), "peak_at": _hm(peak_t), "peak_ts": peak_t,
        "low": round(low_px, 4), "low_pct": _pct(low_px, entry), "low_at": _hm(low_t) if low_px < entry else None,
        "stop_px": round(stop_px, 4), "stop_at": _hm(stop_t) if stop_t else None,
        "stop_first": stop_t is not None and stop_t <= peak_t,
        "milestones": stones, "best_milestone": max([s["pct"] for s in stones if s["reached"]] or [0]),
        "to_peak_min": round((peak_t - start) / 60), "since_min": round((now_t - start) / 60),
        "same_session": dt.datetime.fromtimestamp(now_t, NY).date() == dt.datetime.fromtimestamp(start, NY).date(),
        "ratio": round(gain / dip, 1) if dip > 0 and gain > 0 else None, "giveback": round(giveback, 2),
        "spark": spark(path),
        "last_tradable_at": dt.datetime.fromtimestamp(last_tradable, NY).isoformat(timespec="seconds") if last_tradable else None,
        "gap_min": gap, "data_gap": gap > MAX_GAP_MIN,
    }


RECORD_GAP_MIN = 5            # the Plays page lists any stretch this long with no price on any open play


def record_gaps(items: list[dict], now: dt.datetime) -> dict:
    """Today's price record across the plays open today: the minutes from the first alert to now (or the close)
    when no play got a price. {"from", "to", "gaps": [["11:21", "11:57"], ...], "state"}."""
    day = now.date().isoformat()
    todays = [p for p in items if p.get("date") == day or (p.get("status") == "open" and p.get("expiry", "") >= day)]
    def first_today(p: dict) -> Optional[float]:      # a play from an earlier day starts at its first price today
        pts = [float(t) for t, _ in events.tradable_points(p.get("path") or [])
               if dt.datetime.fromtimestamp(float(t), NY).date() == now.date()]
        return min(pts) if pts else None
    starts = [float(p["alert_ts"]) for p in todays if p.get("date") == day] + [
        s for s in (first_today(p) for p in todays if p.get("date") != day) if s is not None]
    b = events.session_bounds(day)
    if not todays or not b or not starts:
        return {"state": "none", "gaps": []}
    close_t = dt.datetime.combine(now.date(), dt.time(b[1] // 60, b[1] % 60), NY).timestamp()
    start, end = min(starts), min(now.timestamp(), close_t)
    seen = sorted({int(float(t) // 60) for p in todays for t, _ in events.tradable_points(p.get("path") or [])
                   if start <= float(t) <= end})
    marks = [int(start // 60)] + seen + [int(end // 60)]
    hm = lambda m: dt.datetime.fromtimestamp(m * 60, NY).strftime("%H:%M")  # noqa: E731
    raw = [[a, b2] for a, b2 in zip(marks, marks[1:]) if b2 - a > RECORD_GAP_MIN]
    merged: list = []
    for g in raw:      # gaps split by one lone price read as one outage
        merged = merged[:-1] + [[merged[-1][0], g[1]]] if merged and merged[-1][1] == g[0] else merged + [g]
    gaps = [[hm(a), hm(b2)] for a, b2 in merged]
    return {"state": "partial" if gaps else "complete", "from": hm(int(start // 60)), "to": hm(int(end // 60)),
            "gaps": gaps}


def max_gap_min(path: list) -> int:
    """The longest stretch with no price, in minutes, between points on the same day (nights and weekends don't
    count). A long one means a peak or a stop may have been missed."""
    worst = 0.0
    for (a, _), (b, _) in zip(path, path[1:]):
        gap = (b - a) / 60
        if gap > worst and dt.datetime.fromtimestamp(a, NY).date() == dt.datetime.fromtimestamp(b, NY).date():
            worst = gap      # the date check only runs for a gap longer than any seen so far
    return int(worst)


def spark(path: list, n: int = 40) -> list[float]:
    """At most n evenly spread prices for the row's little line."""
    if len(path) <= n:
        return [round(px, 4) for _, px in path]
    step = (len(path) - 1) / (n - 1)
    return [round(path[round(i * step)][1], 4) for i in range(n)]


PRESS_MIN, PRESS_MAX, PRESS_NEAR_HIGH = 8, 25, 0.85
AIR_POCKET_MIN, AIR_POCKET_EARLY = 12, 15
TIME_STOP_MIN = 20


def early_label(o: dict) -> Optional[dict]:
    """Early same-session labels (minutes since the alert)."""
    if not o.get("same_session"):
        return None
    m, first = o["since_min"], o["milestones"][0]
    if PRESS_MIN <= m <= PRESS_MAX and o["now_pct"] >= 25 and o["now"] >= o["peak"] * PRESS_NEAR_HIGH:
        return {"tag": "Press zone", "tone": "good", "text": "Strong early follow-through: +25%% or more inside %d minutes and holding near the high." % PRESS_MAX}
    if m >= AIR_POCKET_MIN and o["now"] <= o["entry"] and first["reached"] and (first["after_min"] or 0) <= AIR_POCKET_EARLY:
        return {"tag": "Air-pocket watch", "tone": "warn", "text": "Hit +25%% in the first %d minutes, now back at or under the entry." % AIR_POCKET_EARLY}
    if m >= TIME_STOP_MIN and not first["reached"] and o["now"] <= o["entry"]:
        return {"tag": "Time-stop watch", "tone": "warn", "text": "Flat past %d minutes without reaching +25%%: lower odds of a +50%% run." % TIME_STOP_MIN}
    return None


def momentum(o: dict, th: Optional[dict] = None) -> dict:
    """One plain label for where the play is right now: the loss cues first (pacecues), then the early labels,
    then the stall cue and the rest."""
    from tracker import pacecues      # pacecues imports pctfmt only; kept local so plays stays light to import
    th = th or pacecues.DEFAULTS
    reached, multi = o["milestones"][0]["reached"], not o.get("same_session", True)
    loss = pacecues.loss_cue(o["now_pct"], o["now"], reached, o["since_min"], multi, th)
    if loss:
        return loss
    stall = pacecues.stall_cue(o["now_pct"], reached, multi, th)
    early = early_label(o) or stall
    if early and not (o["stop_at"] and o["now"] <= o["stop_px"]):
        return early
    if o["stop_at"] and o["now"] <= o["stop_px"]:
        return {"tag": "Stopped", "tone": "bad", "text": "Under the %s stop since %s." % (_money(o["stop_px"]), o["stop_at"])}
    if o["peak_pct"] >= HOLDING_MIN_PCT and o["giveback"] <= HOLDING_MAX_GIVEBACK:
        return {"tag": "Momentum holding", "tone": "good",
                "text": "Held +%d%% or more without a deep pullback (gave back %d%% of the gain)." % (HOLDING_MIN_PCT, round(o["giveback"] * 100))}
    if o["peak_pct"] >= HOLDING_MIN_PCT and o["giveback"] > FADING_GIVEBACK:
        return {"tag": "Fading", "tone": "warn", "text": "Gave back %d%% of the gain since the %s peak." % (round(o["giveback"] * 100), o["peak_at"])}
    if o["now_pct"] < 0:
        return {"tag": "Under entry", "tone": "muted", "text": "Below the entry; the stop is %s." % _money(o["stop_px"])}
    return {"tag": "Building", "tone": "muted", "text": "Up, but not +%d%% yet." % HOLDING_MIN_PCT}


def _money(x: float) -> str:
    return "$%.2f" % x


def follow_through(finished: list[dict], stop_pct: float = DEFAULT_STOP_PCT, score: Callable = outcome) -> Optional[dict]:
    """Of your finished plays that reached +25% before the stop, how many went on to +100%? From your own history."""
    reached = [score(p, stop_pct) for p in finished]
    base = [o for o in reached if o["milestones"][0]["before_stop"]]
    if len(base) < FOLLOW_MIN_PLAYS:
        return None
    on = sum(1 for o in base if o["milestones"][2]["reached"])
    return {"base": len(base), "hit": on, "text": "Past plays that reached +25%%: %d of %d went on to +100%%." % (on, len(base))}


def stats(items: list[dict], stop_pct: float = DEFAULT_STOP_PCT, score: Callable = outcome) -> dict:
    """Hit rates the honest way: every play counts, and the stop-first ones are named."""
    outs = [score(p, stop_pct) for p in items]
    n = len(outs)
    out = {"plays": n, "stop_first": sum(1 for o in outs if o["stop_first"])}
    for i, m in enumerate(MILESTONES):
        out["hit_%d" % m] = sum(1 for o in outs if o["milestones"][i]["reached"])
        out["clean_%d" % m] = sum(1 for o in outs if o["milestones"][i]["before_stop"])
    return out


# ---------------------------------------------------------------- sizing

def sizing(px: float, cfg: dict, cap: Optional[float]) -> dict:
    """Contracts that fit your max cost and your max loss at the option stop, with the stop and sell ladder."""
    from tracker import habits
    stop_pct = float(cfg.get("options_stop_loss_pct") or DEFAULT_STOP_PCT)
    max_order = float(cfg.get("max_option_order_usd") or cfg.get("max_order_usd") or 0)
    each = px * 100
    by_cost = math.floor(max_order / each) if max_order and each else 0
    by_loss = math.floor(cap / (each * stop_pct / 100)) if cap and each else None
    qty = max(0, min(by_cost, by_loss) if by_loss is not None else by_cost)
    tp = float(cfg.get("options_take_profit_pct") or 30)
    ladder = habits.sell_ladder(px, qty, tp, cfg.get("options_scale_step_pct"), float(cfg.get("options_scale_step_share") or 0.25))
    return {"price": round(px, 2), "cost_each": round(each, 2), "qty": qty, "cost": round(qty * each, 2),
            "stop_pct": stop_pct, "stop_px": round(px * (1 - stop_pct / 100), 2),
            "risk": round(qty * each * stop_pct / 100, 2), "max_order": max_order, "max_loss": cap,
            "limited_by": "max loss" if by_loss is not None and by_loss < by_cost else "max cost", "ladder": ladder}


# ---------------------------------------------------------------- the plays file

def load(path=FILE) -> list[dict]:
    doc = read_json(path) or {}
    return [p for p in doc.get("plays") or [] if isinstance(p, dict) and ID_RE.fullmatch(str(p.get("id", "")))]


def save(items: list[dict], path=FILE) -> list[dict]:
    write_json(path, {"plays": items}, indent=None)      # rewritten every minute the market is open
    return items


def new_play(symbol: str, kind: str, strike: float, expiry: str, entry: float, now: dt.datetime, source: str,
             contract: Optional[str] = None, **extra) -> dict:
    if not SYMBOL_RE.fullmatch(symbol) or kind not in ("call", "put") or not entry or entry <= 0:
        raise PlayError("that contract doesn't look right")
    ts = now.timestamp()
    return {"id": secrets.token_hex(4), "symbol": symbol, "kind": kind, "strike": float(strike), "expiry": expiry,
            "contract": contract or occ(symbol, expiry, kind, strike), "source": source,
            "alert_at": now.isoformat(timespec="seconds"), "alert_ts": ts, "date": now.date().isoformat(),
            "entry": round(float(entry), 4), "alerts": [now.strftime("%H:%M")], "path": [[ts, round(float(entry), 4)]],
            "status": "open", **extra}


def find_same(items: list[dict], symbol: str, kind: str, strike: float, expiry: str, day: str) -> Optional[dict]:
    """The play already open today on this exact contract (a repeat alert adds to it instead of a new row)."""
    return next((p for p in items if p["symbol"] == symbol and p["kind"] == kind and abs(p["strike"] - strike) < 1e-6
                 and p["expiry"] == expiry and p["date"] == day), None)


def with_alert(p: dict, now: dt.datetime) -> dict:
    return {**p, "alerts": (p.get("alerts") or []) + [now.strftime("%H:%M")]}


def with_price(p: dict, epoch_s: float, px: float, quote: Optional[dict] = None) -> dict:
    """One more point on the path (one a minute is plenty; a newer price in the same minute replaces it)."""
    path = list(p.get("path") or [])
    if path and int(path[-1][0] // 60) == int(epoch_s // 60):
        path = path[:-1]
    path = (path + [[round(epoch_s), round(px, 4)]])[-MAX_POINTS:]
    from tracker import playplan
    best = playplan.note_best(p.get("best"), quote, dt.datetime.fromtimestamp(epoch_s, NY).strftime("%H:%M"),
                              float(p.get("alert_ts") or 0))
    return {**p, "path": path, **({"quote": quote} if quote else {}), **({"best": best} if best else {})}


def alive(p: dict, today: dt.date) -> bool:
    return p.get("status") == "open" and dt.date.fromisoformat(p["expiry"]) >= today


def tidy(items: list[dict], today: dt.date) -> list[dict]:
    """Expired plays are marked finished; plays older than KEEP_DAYS are dropped."""
    cutoff = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    out = []
    for p in items:
        if p["date"] < cutoff:
            continue
        if p.get("status") == "open" and dt.date.fromisoformat(p["expiry"]) < today:
            p = {**p, "status": "expired"}
        out.append(p)
    return out


def remove(pid: str, path=FILE) -> list[dict]:
    if not ID_RE.fullmatch(str(pid)):
        raise PlayError("unknown play")
    return save([p for p in load(path) if p["id"] != pid], path)
