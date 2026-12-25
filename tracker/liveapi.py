"""The Live Desk's extra endpoints: per-stock context (volume, strength vs the market, expected move, IV rank),
the options you hold (live card), skipped signals and the Health page. Every input is checked here; nothing
places an order.
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from typing import Callable, Optional

from tracker import bars, clock, entryctx, events, freshness, health, held, indicators, insights, optchain, regime, secure, tradepath
from tracker.skills import TRADER, read_json

log = logging.getLogger("liveapi")

CONTEXT_TTL_S = 60
MAX_SYMBOLS = 12
MARKET = ("SPY", "QQQ")
HELD_MARK_TTL_S = 30
_lock = threading.Lock()
_context: dict = {}     # symbol -> (read at, context)
_marks: dict = {}       # contract -> (read at, mark)
FETCH_WORKERS = 4       # price reads side by side, as on the signal board
_fetch_slots = threading.BoundedSemaphore(FETCH_WORKERS)   # shared, so two pages at once still make at most 4 reads


def _symbols(raw: object) -> list[str]:
    out = []
    for s in str(raw or "").upper().split(","):
        s = s.strip()
        if s and held.SYMBOL_RE.fullmatch(s) and s not in out:
            out.append(s)
    return out[:MAX_SYMBOLS]


def _cached(store: dict, key: str, ttl: float):
    with _lock:
        hit = store.get(key)
    return hit[1] if hit and time.time() - hit[0] < ttl else None


def _put(store: dict, key: str, value) -> None:
    with _lock:
        store[key] = (time.time(), value)


def _side_by_side(read: Callable[[str], object], syms: list[str]) -> dict:
    """{symbol: read(symbol)}, a few at a time instead of one after another. A surprise error is raised here, as in
    a plain loop. The threads are daemons, so a slow provider can't hold up quitting the app."""
    out, errors, line, guard = {}, [], iter(syms), threading.Lock()

    def work() -> None:
        while not errors:
            with guard:
                sym = next(line, None)
            if sym is None:
                return
            try:
                with _fetch_slots:
                    out[sym] = read(sym)
            except Exception as e:  # noqa: BLE001 - passed on to the caller below
                errors.append(e)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(FETCH_WORKERS, len(syms)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]
    return out


def _day_change(sym: str, today: str) -> tuple[Optional[float], list]:
    try:
        rows = bars.intraday(sym, today)
    except bars.BarsError as e:
        log.warning("context: %s bars: %s", sym, e)
        return None, []
    return indicators.change_pct(rows, today), rows


def _one(sym: str, now, market: dict) -> dict:
    hit = _cached(_context, sym, CONTEXT_TTL_S)
    if hit:
        return hit
    today, now_min = now.date().isoformat(), now.hour * 60 + now.minute
    chg, rows = _day_change(sym, today)
    out = {"symbol": sym, "change_pct": chg, "rvol": indicators.rvol(rows, today, now_min),
           "trend15": regime.trend_15m(rows, now_min, today), "day_type": regime.day_type(rows, today, now_min),
           "rs": indicators.rel_strength(chg, market.get("SPY"), market.get("QQQ")) if sym not in MARKET else None}
    out["gamma"] = _gamma(sym, now)
    try:
        out.update(indicators.vol_summary(sym, _weekly_chain(sym, now), today, now=now, live=_settled(now)))
    except optchain.ChainError as e:
        out["vol_error"] = str(e)[:120]
    _put(_context, sym, out)
    return out


def _gamma(sym: str, now) -> Optional[dict]:
    """Dealer gamma side from the day's key levels, measured from the live price. None if unavailable."""
    from tracker import keylevels
    try:
        L = keylevels.get(sym, now)
    except Exception as e:  # noqa: BLE001 - the chip is extra; the rest of the context still shows
        log.info("context: %s gamma: %r", sym, e)
        return None
    if L.get("error") or not L.get("regime"):
        return None
    return {"regime": L["regime"], "flip": L.get("flip"), "to_flip_pct": (L.get("to_flip") or {}).get("pct"),
            "state": (L.get("freshness") or {}).get("state")}


def _weekly_chain(sym: str, now, days_out: int = 0) -> dict:
    """The same expiry the desk's option rows use (not a same-day one, whose prices say little)."""
    from tracker import options
    first = optchain.chain(sym)
    exp = options.pick_expiry(first.get("expirations") or [], now.date(), "weekly", days_out)
    return first if not exp or exp == first.get("expiry") else optchain.chain(sym, exp)


def context(q: dict) -> tuple[int, dict]:
    syms = _symbols(q.get("symbols"))
    if not syms:
        return 400, {"error": "no tickers"}
    now = clock.now_ny()
    today = now.date().isoformat()
    market = {}
    for m in MARKET:
        hit = _cached(_context, "~" + m, CONTEXT_TTL_S)
        if hit is None:
            hit = {"chg": _day_change(m, today)[0]}
            _put(_context, "~" + m, hit)
        market[m] = hit["chg"]
    return 200, {"market": market, "gamma": _gamma("SPY", now), "vix": _vix(), "stocks": {s: _one(s, now, market) for s in syms}}


def _vix() -> Optional[dict]:
    """The VIX level and mood (about a minute old), or None if it can't be read."""
    from tracker import vix
    try:
        return vix.level(bars.live_daily(vix.VIX_SYMBOL), live=True)
    except Exception as e:  # noqa: BLE001 - the chip is extra
        log.info("context: VIX: %r", e)
        return None


# ---------------------------------------------------------------- strike chooser
def strikes_page(q: dict, cfg: dict) -> tuple[int, dict]:
    from tracker import options, strikes
    syms = _symbols(q.get("symbol"))
    kind = str(q.get("kind") or "").lower()
    if len(syms) != 1 or kind not in ("call", "put"):
        return 400, {"error": "need one ticker and call or put"}
    out = str(q.get("out") or "0")
    if out not in ("0", "3", "7"):
        return 400, {"error": "out must be 0, 3 or 7"}
    max_loss, max_order, exits = options.option_limits(cfg)
    stop = (exits or {}).get("stop_pct") or 15.0
    now = clock.now_ny()
    try:
        return 200, {"symbol": syms[0], **strikes.compare(_weekly_chain(syms[0], now, int(out)), kind, now, max_order, max_loss, stop)}
    except optchain.ChainError as e:
        return 502, {"error": "Couldn't read %ss from Yahoo: %s" % (kind, str(e)[:120])}
    except ValueError as e:
        return 502, {"error": str(e)}


# ---------------------------------------------------------------- morning brief
BRIEF_TTL_S = 60
BRIEF_MAX = 10


def _yesterday(sym: str, today: str) -> Optional[dict]:
    try:
        rows = [r for r in bars.daily(sym) if r["date"] < today]
    except bars.BarsError as e:
        log.warning("brief: %s daily: %s", sym, e)
        return None
    if not rows:
        return None
    r = rows[-1]
    return {"date": r["date"], "high": round(r["high"], 2), "low": round(r["low"], 2), "close": round(r["close"], 2)}


def brief_page(cfg: dict) -> dict:
    """One screen for 9:00: today's events, your rules, and for each board stock the pre-market gap and range
    with yesterday's high, low and close (the levels a breakout has to clear)."""
    hit = _cached(_context, "~brief", BRIEF_TTL_S)
    if hit:
        return hit
    from tracker import monitor, premarket
    now = clock.now_ny()
    today = now.date().isoformat()
    try:
        syms = [s for s, _ in monitor.board_symbols(today, monitor.positions(today))][:BRIEF_MAX]
    except (OSError, ValueError) as e:
        log.warning("brief: board: %s", e)
        syms = []
    reads = _side_by_side(lambda s: {"symbol": s, "pre": premarket.for_symbol(s, today, now),
                                     "yesterday": _yesterday(s, today)}, syms)
    stocks = [reads[s] for s in syms]
    stocks.sort(key=lambda x: -abs((x["pre"] or {}).get("gap_pct") or 0))
    early = now.hour * 60 + now.minute < premarket.PRE_START
    have_pre = sum(1 for x in stocks if x["pre"])
    pre_why = ("Your board is empty." if not stocks else None if have_pre else
               "Pre-market starts at 4:00 AM ET." if early else "No pre-market prices yet, or Yahoo didn't answer.")
    coverage = {"premarket": freshness.section(have_pre, len(stocks), pending=early, reason=pre_why),
                "yesterday": freshness.section(sum(1 for x in stocks if x["yesterday"]), len(stocks)),
                "calendar": freshness.section(1, 1)}
    out = {"date": today, "now": now.strftime("%H:%M"), "coverage": coverage, "events_today": events.on_day(today),
           "upcoming": events.upcoming(today, skip_low=True)[:4], "next_24h": events.next_hours(now, 24)[:4], "stocks": stocks,
           "rules": {"entries": [cfg.get("no_entries_before"), events.flat_by(today, cfg.get("no_entries_after") or "15:30")],
                     "flat_by": events.flat_by(today, cfg.get("flat_by") or "15:55"),
                     "max_trades": cfg.get("max_trades_per_day"), "max_loss": cfg.get("max_daily_loss_usd"),
                     "max_option_order": cfg.get("max_option_order_usd"),
                     "max_option_loss": cfg.get("max_loss_per_option_trade_usd"),
                     "stop_pct": cfg.get("options_stop_loss_pct"), "take_profit_pct": cfg.get("options_take_profit_pct")}}
    _put(_context, "~brief", out)
    return out


# ---------------------------------------------------------------- sector strength
SECTORS = (("XLK", "Tech"), ("SMH", "Chips"), ("XLC", "Comms"), ("XLY", "Consumer"), ("XLF", "Banks"),
           ("XLI", "Industrials"), ("XLE", "Energy"), ("XLV", "Health"), ("XLP", "Staples"), ("XLU", "Utilities"),
           ("XLB", "Materials"), ("XLRE", "Real estate"))
SECTORS_TTL_S = 120


def _daily_change(sym: str) -> Optional[float]:
    try:
        rows = bars.live_daily(sym)
    except bars.BarsError as e:
        log.warning("sectors: %s: %s", sym, e)
        return None
    if len(rows) < 2 or not rows[-2].get("close"):
        return None
    return round((rows[-1]["close"] / rows[-2]["close"] - 1) * 100, 2)


def sectors_page() -> dict:
    """Each sector fund's % change today and against SPY, strongest first."""
    hit = _cached(_context, "~sectors", SECTORS_TTL_S)
    if hit:
        return hit
    changes = _side_by_side(_daily_change, ["SPY"] + [sym for sym, _ in SECTORS])
    spy = changes["SPY"]
    rows = []
    for sym, name in SECTORS:
        chg = changes[sym]
        if chg is not None:
            rows.append({"symbol": sym, "name": name, "change_pct": chg,
                         "vs_spy": round(chg - spy, 2) if spy is not None else None})
    rows.sort(key=lambda r: -(r["vs_spy"] if r["vs_spy"] is not None else r["change_pct"]))
    out = {"spy": spy, "sectors": rows}
    _put(_context, "~sectors", out)
    return out


# ---------------------------------------------------------------- last close (outside market hours)
LAST_CLOSE_TTL_S = 600


def _session_state(now) -> str:
    """"open" during the regular session, "done" after today's close, "before" otherwise (pre-open, weekend,
    holiday): which daily row is the last finished session."""
    bounds = events.session_bounds(now.date().isoformat())
    if not bounds:
        return "before"
    m = now.hour * 60 + now.minute
    return "open" if bounds[0] <= m < bounds[1] else "done" if m >= bounds[1] else "before"


def last_session(rows: list, today: str, state: str) -> Optional[dict]:
    """The last finished session's close and its % change from the session before, from daily bars. Today's row
    counts only once today's session is over (state "done"). None when there isn't a finished session."""
    done = [r for r in rows if r.get("close") and (r["date"] < today or (state == "done" and r["date"] == today))]
    if not done:
        return None
    last = done[-1]
    prev = done[-2]["close"] if len(done) > 1 else None
    return {"close": round(last["close"], 2), "date": last["date"],
            "change_pct": round((last["close"] / prev - 1) * 100, 2) if prev else None}


def last_close_page(q: dict) -> tuple[int, dict]:
    """For each ticker, the last session's close and that day's change: what the Desk shows instead of a live
    price outside market hours. Daily bars (cached on disk) and kept here 10 minutes, so it is cheap to ask."""
    syms = _symbols(q.get("symbols"))
    if not syms:
        return 400, {"error": "no tickers"}
    now = clock.now_ny()
    today, state = now.date().isoformat(), _session_state(now)
    out = {}
    for s in syms:
        key = "~close:%s:%s:%s" % (s, today, state)
        hit = _cached(_context, key, LAST_CLOSE_TTL_S)
        if hit is None:
            try:
                hit = {"v": last_session(bars.live_daily(s), today, state)}
                _put(_context, key, hit)
            except bars.BarsError as e:   # not kept, so the next ask tries again
                log.info("last close: %s: %s", s, e)
                hit = {"v": None}
        out[s] = hit["v"]
    return 200, {"market_open": state == "open", "closes": out}


# ---------------------------------------------------------------- held options
def sell_price(c: dict) -> Optional[float]:
    """What selling now would get (fill-realistic): the bid. With no quotes at all (Yahoo sends 0 x 0 outside
    market hours) the last trade stands in; a 0 bid with an ask means nobody is buying, so it counts as 0."""
    bid, ask = c.get("bid") or 0, c.get("ask") or 0
    if bid > 0:
        return round(float(bid), 2)
    if ask > 0:
        return 0.0
    return c.get("lastPrice") or None


def _mark(rec: dict) -> Optional[float]:
    """Your held option at the bid (what you would get selling now)."""
    hit = _cached(_marks, rec["contract"], HELD_MARK_TTL_S)
    if hit is not None:
        return hit
    try:
        first = optchain.chain(rec["symbol"])
        exp = next((e for e in first.get("expirations") or []
                    if time.strftime("%Y-%m-%d", time.gmtime(e)) == rec["expiry"]), None)
        ch = first if exp is None or exp == first.get("expiry") else optchain.chain(rec["symbol"], exp)
    except optchain.ChainError as e:
        log.warning("held: %s: %s", rec["contract"], e)
        return None
    for c in (ch.get("calls") or []) + (ch.get("puts") or []):
        if c.get("contractSymbol") == rec["contract"]:
            mark = sell_price(c)
            _put(_marks, rec["contract"], mark)
            return mark
    return None


def held_page(cfg: dict) -> dict:
    now = clock.now_ny()
    flat = events.flat_by(now.date().isoformat(), cfg.get("flat_by") or "15:55")
    out = []
    for rec in held.load()["open"]:
        mark = _mark(rec)
        if mark:
            held.note_high(rec["id"], mark)
            held.note_peak(rec["id"], mark, now)
            tradepath.add_point(rec["id"], now.timestamp(), mark)
            rec = next((r for r in held.load()["open"] if r["id"] == rec["id"]), rec)
        out.append(held.plan(rec, mark, cfg, now, flat))
    return {"held": out, "flat_by": flat}


def held_change(body: dict, cfg: Optional[dict] = None) -> dict:
    """{"op": "add", ...the contract...} | {"op": "sell", "id", "qty", "price"} | {"op": "remove", "id"}."""
    op, now = body.get("op"), clock.now_ny()
    if op == "add":
        rec = held.add(body, now)
        secure.audit("held add", {"contract": rec["contract"], "qty": rec["qty_start"], "price": rec["entry"]})
        _save_context(rec, cfg or {}, now)
        return {"ok": True, "id": rec["id"]}
    if op == "sell":
        rec = held.sell(str(body.get("id")), body.get("qty"), body.get("price"), now, grade=body.get("grade"),
                        review={k: body.get(k) for k in ("went_right", "would_change")})
        secure.audit("held sell", {"contract": rec["contract"], "qty": body.get("qty"), "price": body.get("price")})
        if rec["qty_left"] == 0:
            t = _journal(rec, cfg or {})
            secure.audit("journal from desk", {"id": t["id"], "exit": t["exit"], "grade": t["grade"]})
        return {"ok": True, "left": rec["qty_left"]}
    if op == "remove":
        held.remove(str(body.get("id")))
        secure.audit("held remove", {"id": body.get("id")})
        return {"ok": True}
    raise ValueError("unknown change")


def _save_context(rec: dict, cfg: dict, now) -> None:
    """The entry snapshot and the first path point (the trade is already saved; this only adds to it)."""
    try:
        held.set_context(rec["id"], entryctx.snapshot(rec, cfg, now))
    except Exception as e:  # noqa: BLE001 - never lose the trade over its context
        log.warning("held: context for %s: %r", rec["contract"], e)
    mark = _mark(rec)
    if mark:
        tradepath.add_point(rec["id"], now.timestamp(), mark)


def _journal(rec: dict, cfg: dict) -> dict:
    """The closed position into the journal, with its outcome from the path so far."""
    from tracker import tradestats
    out = tradestats.outcome(rec, tradepath.load(rec["id"]), cfg)
    return held.to_journal(rec, stop_pct=tradestats.stop_pct(cfg), outcome=out)


def finish_day(day: str, cfg: dict) -> int:
    """After 4:00 PM: save each position closed today with its full-day outcome, and drop old path files."""
    done = 0
    for rec in held.load()["closed"]:
        if rec.get("sells") and rec["sells"][-1]["at"][:10] == day:
            _journal(rec, cfg)
            done += 1
    tradepath.prune(dt.date.fromisoformat(day))
    return done


def record_paths(now) -> int:
    """One bid a minute for each open position, and for ones closed today until 4:00 PM. Returns points saved."""
    book, saved = held.load(), 0
    for closed, rows in ((False, book["open"]), (True, book["closed"])):
        for rec in rows:
            if not tradepath.recording(rec, now, closed):
                continue
            mark = _mark(rec)
            if mark and tradepath.add_point(rec["id"], now.timestamp(), mark):
                saved += 1
    return saved


# ---------------------------------------------------------------- skips
def skip_change(body: dict) -> dict:
    rec = insights.skip_record(body.get("symbol"), body.get("side"), body.get("price"), body.get("level"),
                               body.get("reason"), clock.now_ny())
    insights.add_skip(rec)
    secure.audit("skip", rec)
    return {"ok": True}


# ---------------------------------------------------------------- health
def health_page(live) -> dict:
    status = dict(live.status) if live else {}
    rep = health.report(status, bool(live) and _open())
    rep["audit_log"] = _audit_tail()
    return rep


IV_FROM_MIN, IV_UNTIL_MIN = 9 * 60 + 45, 15 * 60 + 45   # skip the open's and close's jumpy quotes


def _settled(now) -> bool:
    from tracker import livestream
    return livestream.market_open(now) and IV_FROM_MIN <= now.hour * 60 + now.minute <= IV_UNTIL_MIN


def _open() -> bool:
    from tracker import livestream
    return livestream.market_open(clock.now_ny())


def _audit_tail(n: int = 10) -> list[dict]:
    from tracker.skills import read_jsonl
    return read_jsonl(secure.AUDIT)[-n:][::-1]


def events_page() -> dict:
    today = clock.now_ny().date().isoformat()
    return {"today": events.on_day(today), "upcoming": events.upcoming(today), "own_file": str(TRADER / "events.json"),
            "own": bool(read_json(TRADER / "events.json"))}
