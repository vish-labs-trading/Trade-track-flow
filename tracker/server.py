"""The interactive app: a small local web server over track.py.

Listens on 127.0.0.1 only. Every button maps to one whitelisted track.py command with validated
arguments (no shell). It cannot place, approve or cancel orders: none of those commands exist here.
Practice mode runs the same commands against a copy of trader/ in ./practice with a pinned clock.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

from tracker import (accounts, bars, clock, commentary, enginescore, flow, freshness, follows, health, indicators, keylevels, leanline, leanv2, liveapi, orbdata, recap, tradestats, monitor, netguard, plays,
                     playscan, playspage, secure)
from tracker import deskalerts, events, hub, livestream
from tracker.skills import APP_ROOT, TRADER, append_jsonl, read_json

log = logging.getLogger("server")

APP_HTML = Path(__file__).resolve().parent / "app.html"
NEWS_HTML = Path(__file__).resolve().parent / "news.html"
FLOW_HTML = Path(__file__).resolve().parent / "flow.html"
DESK_HTML = Path(__file__).resolve().parent / "desk.html"
WORKSPACE_HTML = Path(__file__).resolve().parent / "workspace.html"
HEALTH_HTML = Path(__file__).resolve().parent / "health.html"
LIVE = None   # the live watcher (set by serve); the Live Desk reads its snapshot
PAGES = {"/": APP_HTML, "/news": NEWS_HTML, "/flow": FLOW_HTML, "/desk": DESK_HTML, "/health": HEALTH_HTML, "/workspace": WORKSPACE_HTML}
STATIC = {name: Path(__file__).resolve().parent / name for name in ("board.js", "ticket.js", "options.js", "news.js", "flow.js", "habits.js", "desk.js", "candles.js", "deskopts.js", "deskextra.js", "health.js", "today.js", "results.js", "plays.js", "levels.js", "lean.js", "orbchart.js", "wscards.js", "ws.js", "wsutil.js", "wsresults.js", "wsdrawer.js", "wsrecap.js", "wspalette.js", "wsdays.js", "wsalerts.js", "wsbrief.js", "wsadd.js", "wsjournal.js", "wsengines.js", "wscal.js", "wspacks.js", "wsstory.js")}
TRACK = APP_ROOT / "track.py"
PRACTICE_ROOT = APP_ROOT / "practice"
SEED_FILES = ("config.json", "tracker.json", "focus.json", "watchlist.json", "universe.txt",
              "news_latest.json", "pelosi_latest.json", "metrics.json", "accounts.json")
MAX_BODY = 8192
IMPORT_MAX_BODY = 128 * 1024   # a CSV of past trades (tradeadd.MAX_ROWS rows at most)
REQUEST_TIMEOUT_S = 30
OFFSET_RE = re.compile(r"^\d{1,6}$")
PERMISSIONS = "camera=(), microphone=(), geolocation=(), payment=(), usb=(), clipboard-read=()"
MAX_POST_LEN = 1000
MAX_WATCH_TEXT = 4000
MAX_CALLOUT_TEXT = 6000
JOB_LINES_MAX = 5000
STATE_TIMEOUT_S = 60

SYMBOL_RE = re.compile(r"^[A-Z]{1,5}(\.[A-Z])?$")
NOW_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SETUP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,19}$")
TIME_RE = re.compile(r"^\d{1,2}:\d{2}( ?[AaPp][Mm])?$")
TARGET_RE = re.compile(r"^(\d(\.\d)?R)$")

TOKEN = secrets.token_urlsafe(24)
# Inline script only with this page's nonce; data only from this server; news links open elsewhere.
CSP = ("default-src 'none'; script-src 'nonce-%s'; style-src 'unsafe-inline'; connect-src 'self'; frame-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors %s")
FRAMEABLE = {"/desk"}   # shown inside the tracker's Live Desk tab; only this server may frame it


class BadInput(ValueError):
    pass


# ---------------------------------------------------------------- validation

def sym(v: object) -> str:
    s = str(v or "").strip().upper().lstrip("$")
    if not SYMBOL_RE.fullmatch(s):
        raise BadInput("ticker must look like TSLA or BRK.B")
    return s


def num(v: object, name: str, required: bool = True) -> Optional[str]:
    if v in (None, ""):
        if required:
            raise BadInput("%s is required" % name)
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise BadInput("%s must be a number" % name)
    if not 0 < f < 1e7:
        raise BadInput("%s must be positive" % name)
    return repr(f)


def matching(v: object, pattern: re.Pattern, name: str, required: bool = True) -> Optional[str]:
    s = str(v or "").strip()
    if not s:
        if required:
            raise BadInput("%s is required" % name)
        return None
    if not pattern.fullmatch(s):
        raise BadInput("%s looks wrong: %s" % (name, s[:20]))
    return s


def opt(flag: str, value: Optional[str]) -> list[str]:
    return [flag, value] if value is not None else []


def monitor_args(p: dict) -> list[str]:
    """track.py arguments for a watchlist change (runs instantly, not as a console job)."""
    op = str(p.get("op", ""))
    span = str(p.get("for") or "day")
    if span not in ("day", "week", "keep"):
        raise BadInput("for must be day, week or keep")
    if op in ("paste", "preview"):
        text = str(p.get("text", "")).strip()
        if not text or len(text) > MAX_WATCH_TEXT:
            raise BadInput("paste your list (up to %d characters)" % MAX_WATCH_TEXT)
        # --text=VALUE keeps a list that starts with "-" from being read as a flag
        return ["monitor", "paste", "--text=" + text, "--for", span, "--json"] + (["--dry-run"] if op == "preview" else [])
    if op == "add":
        return ["monitor", "add", sym(p.get("symbol")), "--for", span, "--json"]
    if op == "remove":
        return ["monitor", "remove", sym(p.get("symbol")), "--json"]
    if op in ("clear", "list"):
        return ["monitor", op, "--json"]
    raise BadInput("unknown watchlist change")


def callout_args(p: dict) -> list[str]:
    """track.py arguments to read (preview) or save his posts for today."""
    op = str(p.get("op", ""))
    if op == "list":
        return ["callouts", "list", "--json"]
    if op not in ("paste", "preview"):
        raise BadInput("unknown levels change")
    text = str(p.get("text", "")).strip()
    if not text or len(text) > MAX_CALLOUT_TEXT:
        raise BadInput("paste his posts (up to %d characters)" % MAX_CALLOUT_TEXT)
    return (["callouts", "paste", "--text=" + text, "--json"] + (["--dry-run"] if op == "preview" else [])
            + (["--replace"] if p.get("replace") else []))


OCC_RE = re.compile(r"[A-Z]{1,6}\d{6}[CP]\d{8}")
QTY_RE = re.compile(r"[1-9]\d?")  # 1 to 99 contracts


def days_out(q: dict) -> int:
    """The expiry switch: 0 = the next expiry, 3 or 7 = the first at least that many days out."""
    v = q.get("out") or "0"
    if v not in ("0", "3", "7"):
        raise BadInput("out must be 0, 3 or 7")
    return int(v)


def options_args(q: dict) -> list[str]:
    kind, style = q.get("kind", "call"), q.get("style", "weekly")
    if kind not in ("call", "put") or style not in ("weekly", "leaps"):
        raise BadInput("kind must be call or put, style weekly or leaps")
    return ["options", sym(q.get("symbol")), "--kind", kind, "--style", style, "--days-out", str(days_out(q)), "--json"]


def build_args(action: str, p: dict) -> list[str]:
    """The track.py arguments for one button. Anything not listed here cannot run."""
    if action in ("status", "orb", "watch", "dashboard"):
        return [action] + (["--no-open"] if action == "dashboard" else [])
    if action == "morning":
        args = ["morning", "--no-open"]
        if p.get("skip_scan"):
            args.append("--skip-scan")
        if p.get("symbols"):
            args += ["--symbols", ",".join(sym(x) for x in str(p["symbols"]).split(",") if x.strip())]
        return args
    if action == "plan":
        args = ["plan", sym(p.get("symbol"))]
        args += opt("--target", matching(p.get("target"), TARGET_RE, "target", required=False))
        return args
    if action == "earnings":
        return ["earnings"] + [sym(x) for x in str(p.get("symbols", "")).split(",") if x.strip()][:5]
    if action == "follow_add":
        handle, symbol, note = follows.validate(str(p.get("handle", "")), str(p.get("symbol", "")), str(p.get("note", "")))
        return ["follow", "add", handle, symbol] + ([note] if note else [])
    if action in ("follow_check", "follow_list"):
        return ["follow", action.split("_")[1]]
    if action == "account_add":
        return ["account", "add", accounts.norm_handle(str(p.get("handle", "")))]
    if action == "account_score":
        return ["account", "score"] + ([accounts.norm_handle(str(p["handle"]))] if p.get("handle") else [])
    if action == "account_paste":
        text = str(p.get("text", "")).strip()
        if not text or len(text) > MAX_POST_LEN:
            raise BadInput("paste the post's text (up to %d characters)" % MAX_POST_LEN)
        # --text=VALUE keeps a post that starts with "-" from being read as a flag
        return (["account", "paste", accounts.norm_handle(str(p.get("handle", ""))), "--text=" + text]
                + opt("--posted", matching(p.get("posted"), NOW_RE, "posted time", required=False)))
    if action == "option_order":
        args = options_args({**p, "symbol": p.get("symbol")})[:-1]  # validated symbol/kind/style, minus --json
        args[0] = "option-order"
        args += opt("--contract", matching(p.get("contract"), OCC_RE, "contract", required=False))
        if p.get("qty") not in (None, ""):
            args += ["--qty", matching(str(p["qty"]), QTY_RE, "contracts")]
        return args
    if action == "robinhood_ticket":
        return ["robinhood", "ticket"]
    if action == "robinhood_bought":
        return ["robinhood", "bought", "--price", num(p.get("price"), "fill price")] + opt("--qty", num(p.get("qty"), "shares", required=False))
    if action == "robinhood_sold":
        return (["robinhood", "sold", "--price", num(p.get("price"), "sell price")]
                + opt("--qty", num(p.get("qty"), "shares", required=False))
                + (["--symbol", sym(p["symbol"])] if p.get("symbol") else []))
    if action == "habits":
        return ["habits"]
    if action in ("sitout_on", "sitout_off"):
        return ["sitout", action.split("_")[1]]
    if action in ("journal_sync", "journal_stats"):
        return ["journal", action.split("_")[1]]
    if action == "journal_add":
        return (["journal", "add", sym(p.get("symbol")),
                 "--entry-time", matching(p.get("entry_time"), TIME_RE, "entry time"),
                 "--entry", num(p.get("entry"), "entry"), "--exit", num(p.get("exit"), "exit"),
                 "--qty", num(p.get("qty"), "shares")]
                + opt("--date", matching(p.get("date"), DATE_RE, "date", required=False))
                + opt("--stop", num(p.get("stop"), "stop", required=False))
                + opt("--trigger", num(p.get("trigger"), "trigger", required=False))
                + opt("--setup", matching(p.get("setup"), SETUP_RE, "setup", required=False))
                + (["--option"] if p.get("option") is True else []))
    raise BadInput("unknown action")


# ---------------------------------------------------------------- option flow (read in-process, no track.py run)

def _flow_health(title: str, body: str) -> None:
    """A stopped (or restarted) flow ticker goes to the live alerts list and a notification."""
    from tracker import livestream
    if LIVE is not None and hasattr(LIVE, "health_notice"):
        LIVE.health_notice(title, body)
    else:
        livestream.notify(livestream.health_alert(title, body))


COLLECTOR = flow.Collector(on_health=_flow_health)


def _int(v: object, name: str, default: int) -> int:
    if v in (None, ""):
        return default
    try:
        return int(str(v))
    except ValueError:
        raise BadInput("%s must be a whole number" % name)


def flow_page(q: dict) -> dict:
    """The Flow page's data for one ticker. flow.page validates the window, strikes, time and date."""
    now = clock.now_ny()
    data = flow.page(q.get("symbol") or None, _int(q.get("window"), "window", 3), _int(q.get("strikes"), "strikes", 7),
                     q.get("at") or None, q.get("date") or None, now)
    held_back = [x for x in COLLECTOR.skipped if x["why"].startswith("Yahoo")]
    from tracker import flownames
    day = (data.get("view") or {}).get("date")
    try:
        board = {s for s, _ in monitor.board_symbols(now.date().isoformat(), monitor.positions(now.date().isoformat()))}
    except (OSError, ValueError) as e:
        log.warning("flow names: board: %s", e)
        board = set()
    names = flownames.names(day, board) if day else None
    return {**data, "names": names, "errors": COLLECTOR.errors, "suggest": flow_suggestions(now), "max_symbols": flow.MAX_SYMBOLS,
            "auto_skipped": held_back + data.get("auto_skipped", []), "auto_max": flow.max_total(flow.config())}


CANDLE_TTL_S = 15     # the desk asks every ~30s per stock; one Yahoo read serves every open tab
_candles: dict = {}
_desk_opts: dict = {}   # (symbol, days out) -> (read at, call + put for the Live Desk)
_candles_lock = threading.Lock()


def _five_minute(rows: list[dict]) -> list[list]:
    """[epoch, o, h, l, c, v] per 5-minute bucket. Yahoo's last row is the latest trade at an odd second; it joins its bucket."""
    out: list[list] = []
    for r in rows:
        t = int(dt.datetime.fromisoformat(r["t"]).timestamp()) // 300 * 300
        if out and out[-1][0] == t:
            last = out[-1]
            out[-1] = [t, last[1], max(last[2], r["high"]), min(last[3], r["low"]), r["close"], last[5] + r["volume"]]
        else:
            out.append([t, r["open"], r["high"], r["low"], r["close"], r["volume"]])
    return out


def candles_page(q) -> tuple[int, dict]:
    """Today's 5-minute candles for one stock as [epoch_s, open, high, low, close, volume] rows (15m is built in the page)."""
    sym = (q.get("symbol") or "").strip().upper()
    if not bars.valid(sym):
        return 400, {"error": "Not a ticker: %r" % sym[:12], "bars": []}
    with _candles_lock:
        hit = _candles.get(sym)
    if hit and time.time() - hit[0] < CANDLE_TTL_S:
        return 200, hit[1]
    try:
        rows = bars.session_5m(sym)
    except bars.BarsError as e:
        log.warning("candles: %s: %s", sym, e)
        return 502, {"symbol": sym, "error": "Couldn't read candles from Yahoo right now.", "bars": hit[1]["bars"] if hit else []}
    out = {"symbol": sym, "bars": _five_minute(rows)}
    with _candles_lock:
        _candles[sym] = (time.time(), out)
    return 200, out


def served(out: dict) -> dict:
    """The payload with its freshness stamps aged for this moment, and Yahoo's back-off as the reason when it applies."""
    st = netguard.status(netguard.STATE)
    push = "Yahoo asked us to slow down; trying again in %d s." % st["seconds_left"] if st["cooling"] else None
    return freshness.served(out, clock.now_ny(), push)


def levels_page(q) -> tuple[int, dict]:
    """Key levels (gamma regime, walls, flip, max pain, 7-day expected move) for one symbol, saved once a day."""
    sym = (q.get("symbol") or "SPY").strip().upper()
    if not bars.valid(sym):
        return 400, {"error": "Not a ticker: %r" % sym[:12]}
    return 200, served(keylevels.get(sym, refresh=q.get("refresh") == "1"))


RESULT_CHOICES = {"sessions": ("all", "1", "5", "20"), "side": ("all", "call", "put"),
                  "scope": ("all", "index", "single"), "grade": ("all", "A", "B", "C")}
TRADE_ID_RE = re.compile(r"^[A-Za-z0-9_.:+-]{1,80}$")   # journal ids carry dates and times


def _choices(q) -> dict:
    out = {"day": None}
    day = q.get("day") or None
    if day:
        try:
            if not DATE_RE.fullmatch(day):
                raise ValueError
            out["day"] = dt.date.fromisoformat(day).isoformat()
        except ValueError:
            raise BadInput("day must look like 2026-12-18") from None
    for k, allowed in RESULT_CHOICES.items():
        v = q.get(k) or "all"
        if v not in allowed:
            raise BadInput("%s must be one of %s" % (k, ", ".join(allowed)))
        out[k] = v
    return out


def results_page(q) -> tuple[int, dict]:
    """Hit rates (Wilson 95% ranges), outcome mix and breakdowns for your option trades, with the trade list."""
    try:
        f = _choices(q)
    except BadInput as e:
        return 400, {"error": str(e)}
    cfg, now = rules(), clock.now_ny()
    rows = tradestats.pick(tradestats.gather(cfg), now.date(), None if f["sessions"] == "all" else int(f["sessions"]),
                           f["side"], f["scope"], f["grade"], f["day"])
    return 200, {"filters": f, "stats": tradestats.stats(rows, cfg), "basis": "In at what you paid, out at the bid.",
                 "as_of": now.isoformat(timespec="seconds"),
                 "trades": [{**r, "outcome": recap._short(r["outcome"])} for r in reversed(rows)]}


def trade_page(q) -> tuple[int, dict]:
    pid = q.get("id") or ""
    if not TRADE_ID_RE.fullmatch(pid):
        return 400, {"error": "unknown trade"}
    try:
        f = _choices(q)
    except BadInput as e:
        return 400, {"error": str(e)}
    cfg, now = rules(), clock.now_ny()
    rows = tradestats.pick(tradestats.gather(cfg), now.date(), None if f["sessions"] == "all" else int(f["sessions"]),
                           f["side"], f["scope"], f["grade"], f["day"])
    d = tradestats.detail(list(reversed(rows)), pid)
    return (200, d) if d else (404, {"error": "unknown trade"})


def alerts_page(q) -> tuple[int, dict]:
    """Alerts sent on a day (default today), newest first, with delivery and the live feed's state now."""
    day = q.get("day") or None
    try:
        if day and not DATE_RE.fullmatch(day):
            raise ValueError
        if day:
            dt.date.fromisoformat(day)
    except ValueError:
        return 400, {"error": "day must look like 2026-12-18"}
    from tracker import alertlog, livestream
    stream = health.stream_health(LIVE.status, livestream.market_open(clock.now_ny())) if LIVE else {"level": "off", "line": "Live alerts are off (the app's watcher isn't running)"}
    return 200, alertlog.page(day, livestream.ALERT_LOG, stream)


def catalysts_page() -> tuple[int, dict]:
    """The brief's catalysts: next release from the calendar, earnings this week on your board with implied moves."""
    from tracker import briefcat
    today = clock.now_ny().date().isoformat()
    try:
        syms = [s for s, _ in monitor.board_symbols(today, monitor.positions(today))]
    except (OSError, ValueError) as e:
        log.warning("catalysts: board: %s", e)
        syms = []
    return 200, briefcat.page(syms)


def trade_add_change(path: str, body: dict) -> tuple[int, dict]:
    """Add a closed option trade by hand, or import a CSV of them, to your journal (only trades not already there)."""
    from tracker import held, tradeadd
    stop = float(rules().get("options_stop_loss_pct") or 15)
    try:
        if path == "/api/trade-add":
            if not isinstance(body.get("trade"), dict):
                raise ValueError("expected a trade")
            return 200, tradeadd.add_one(body["trade"], held.JOURNAL, stop)
        if not isinstance(body.get("csv"), str):
            raise ValueError("expected the CSV's text")
        return 200, tradeadd.import_csv(body["csv"], held.JOURNAL, stop)
    except ValueError as e:
        return 400, {"error": str(e)}


def journal_page() -> tuple[int, dict]:
    from tracker import held, journalview
    return 200, journalview.page(held.JOURNAL, rules())


def trade_remove_change(body: dict) -> tuple[int, dict]:
    """Take a trade you added by hand (or from a CSV) out of your journal."""
    from tracker import held, journalview
    tid = body.get("id")
    if not isinstance(tid, str) or not TRADE_ID_RE.fullmatch(tid):
        return 400, {"error": "unknown trade"}
    try:
        return 200, journalview.remove(tid, held.JOURNAL)
    except ValueError as e:
        return 400, {"error": str(e)}


def days_page(q) -> tuple[int, dict]:
    """The day strip: the 10 weekdays up to `end` (default today) with your option trade count on each."""
    end = q.get("end") or None
    try:
        if end and not DATE_RE.fullmatch(end):
            raise ValueError
        today = clock.now_ny().date()
        last = min(dt.date.fromisoformat(end), today) if end else today
    except ValueError:
        return 400, {"error": "end must look like 2026-12-18"}
    return 200, {"days": tradestats.day_strip(tradestats.gather(rules()), last), "today": today.isoformat()}


def recap_page(q) -> tuple[int, dict]:
    day = q.get("day") or None
    if day and not DATE_RE.fullmatch(day):
        return 400, {"error": "day must look like 2026-12-18"}
    try:
        return 200, recap.page(rules(), day)
    except ValueError:
        return 400, {"error": "not a date"}


DESK_OPT_TTL_S = 60   # Yahoo's option prices move slowly (and lag); the desk estimates between reads from the stock


def _desk_contract(c: dict) -> dict:
    """The options card cut down to what a Live Desk card shows: the picked contract and its buy / sell / stop prices."""
    base = {"kind": c.get("kind"), "verdict": c.get("verdict"), "reasons": (c.get("reasons") or [])[:2],
            "badges": c.get("badges") or [], "index_lean": c.get("index_lean"),
            "expiry": c.get("expiry"), "dte": c.get("dte"), "stock_at": c.get("price"), "levels": c.get("levels"),
            "exits": c.get("exits")}
    rows = c.get("contracts") or []
    if not rows:
        return base
    o = rows[c.get("pick") or 0]
    press = o.get("press") or {}
    return {**base, "contract": o["contract"], "strike": o["strike"], "limit": o["limit"], "stop_px": o.get("stop_px"),
            "target_px": o.get("target_px"), "delta": o.get("delta"), "live_quote": o.get("live_quote"),
            "bid": o.get("bid"), "ask": o.get("ask"), "cost_each": o.get("cost_each"), "qty": o.get("qty"),
            "iv": o.get("iv"), "spread_pct": o.get("spread_pct"), "theta_day": o.get("theta_day"),
            "theta_hour": indicators.theta_per_hour(o.get("theta_day")), "expiry_label": c.get("expiry"),
            "trail_pct": press.get("trail_pct"), "ladder": press.get("ladder"), "issues": (o.get("issues") or [])[:3]}


def desk_options_page(q) -> tuple[int, dict]:
    """The call and the put the options card would pick for one stock, with option buy limit, take profit and stop."""
    raw = (q.get("symbol") or "").strip().upper()
    if not SYMBOL_RE.fullmatch(raw):
        return 400, {"error": "Not a ticker: %r" % raw[:12]}
    try:
        out_days = days_out(q)
    except BadInput as e:
        return 400, {"error": str(e)}
    with _candles_lock:
        hit = _desk_opts.get((raw, out_days))
    if hit and time.time() - hit[0] < DESK_OPT_TTL_S:
        return 200, hit[1]
    from tracker import options
    cfg = rules()
    max_loss, max_order, exits = options.option_limits(cfg)
    stop_pct = exits["stop_pct"] if exits else float(cfg.get("options_stop_loss_pct") or 15)
    out = {"symbol": raw, "at": time.time(), "days_out": out_days,
           "limits": {"max_loss": max_loss, "max_order": max_order, "stop_pct": stop_pct}}
    for kind in ("call", "put"):
        text = run_quick(["options", raw, "--kind", kind, "--style", "weekly", "--days-out", str(out_days), "--json"], None)
        try:
            out[kind] = _desk_contract(json.loads(text))
        except ValueError:
            out[kind] = {"kind": kind, "verdict": "NO DATA", "reasons": ["Couldn't read %ss from Yahoo right now." % kind]}
    with _candles_lock:
        _desk_opts[(raw, out_days)] = (time.time(), out)
    return 200, out


def plays_page(q: dict) -> dict:
    """The Plays tab: today's plays, open swings, finished ones, hit rates and one play in full."""
    pick = q.get("id") or None
    if pick and not plays.ID_RE.fullmatch(pick):
        raise BadInput("unknown play")
    return playspage.page(clock.now_ny(), q.get("sort") or "newest", pick)


def plays_change(p: dict) -> dict:
    """{"op": "add", "text": "INTC 61C 12/4 @0.98"} | {"op": "remove", "id"}."""
    op = p.get("op")
    if op == "add":
        text = str(p.get("text") or "")[:80]
        play = playscan.add_typed(text, clock.now_ny())
        return {"ok": True, "id": play["id"]}
    if op == "remove":
        plays.remove(str(p.get("id") or ""))
        return {"ok": True}
    raise BadInput("unknown plays change")


def flow_suggestions(now) -> list[str]:
    """Watchlist tickers you don't track flow for yet: one click to add them."""
    have = {i["symbol"] for i in flow.tracked()} | {i["symbol"] for i in flow.poll_list(lambda: flow.board_for(now.date().isoformat()), flow.config())[0]}
    try:
        return [s for s in monitor.load(now.date().isoformat()) if s not in have]
    except (OSError, ValueError) as e:   # a broken watchlist file must not break the flow page
        log.warning("flow: could not read the watchlist: %s", e)
        return []


def flow_change(p: dict) -> dict:
    """Add or remove a tracked ticker, or pick its expiration; then read it right away."""
    if not isinstance(p, dict):
        raise BadInput("bad request")
    op = str(p.get("op", ""))
    if op == "add":   # one ticker or a pasted list
        out = flow.add_many(p.get("symbol"))
        if out["added"]:   # read the new ones now, in the background so the page answers at once
            threading.Thread(target=lambda: [COLLECTOR.poll(only=s) for s in out["added"]], daemon=True).start()
        return {**out, "errors": COLLECTOR.errors}
    if op == "remove":
        items = flow.remove(p.get("symbol"))
    elif op == "expiry":
        items = flow.set_expiry(p.get("symbol"), _int(p.get("expiry"), "expiration", 0) or None)
    else:
        raise BadInput("unknown flow change")
    if op != "remove":
        COLLECTOR.poll(only=flow.norm(p.get("symbol")))
    return {"symbols": items, "errors": COLLECTOR.errors}


# ---------------------------------------------------------------- running track.py

def seed_practice(reset: bool = False) -> None:
    """A practice copy of trader/: your rules and today's scan, none of your real orders or journal."""
    trader = PRACTICE_ROOT / "trader"
    if reset and PRACTICE_ROOT.exists():
        shutil.rmtree(PRACTICE_ROOT)
    trader.mkdir(parents=True, exist_ok=True)
    for name in SEED_FILES:
        src = APP_ROOT / "trader" / name
        if src.exists() and not (trader / name).exists():
            shutil.copy2(src, trader / name)


def command(args: list[str], practice_now: Optional[str]) -> tuple[list[str], dict]:
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    pre: list[str] = []
    if practice_now:
        seed_practice()
        env["TRACKER_ROOT"] = str(PRACTICE_ROOT)
        pre = ["--now", practice_now]
    return [sys.executable, str(TRACK)] + pre + args, env


QUICK_SLOTS = threading.BoundedSemaphore(6)   # at most 6 helper commands at once, so a flood can't swamp the Mac


def run_quick(args: list[str], practice_now: Optional[str], timeout: float = STATE_TIMEOUT_S) -> str:
    cmd, env = command(args, practice_now)
    if not QUICK_SLOTS.acquire(timeout=STATE_TIMEOUT_S):
        return ""
    try:
        proc = subprocess.run(cmd, cwd=str(APP_ROOT), env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return ""
    finally:
        QUICK_SLOTS.release()
    return proc.stdout


NEWS_REFRESH_TIMEOUT_S = 180


class NewsRefresh:
    """Reads newer news in the background, one read at a time however many pages ask."""

    def __init__(self) -> None:
        self._lock, self._done = threading.Lock(), threading.Event()
        self._done.set()
        self._failed = float("-inf")

    @property
    def running(self) -> bool:
        return not self._done.is_set()

    @property
    def failed_lately(self) -> bool:
        """The last read brought nothing new, in the last few minutes: don't ask again yet."""
        from tracker import newsfeed
        return newsfeed.tried_lately() or time.monotonic() - self._failed < newsfeed.CACHE_TTL_S

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self._done.clear()
        try:
            threading.Thread(target=self._run, daemon=True, name="news-refresh").start()
        except RuntimeError:   # no thread to spare: the next load tries again
            self._done.set()
            raise

    def _run(self) -> None:
        from tracker import newsfeed
        try:
            run_quick(["news-page", "--refresh"], None, NEWS_REFRESH_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 - the page keeps the saved copy and says so
            log.warning("news refresh: %r", e)
        finally:
            self._failed = float("-inf") if newsfeed.fresh() else time.monotonic()
            self._done.set()

    def wait(self, timeout: float) -> None:
        self._done.wait(timeout)


NEWS_REFRESH = NewsRefresh()


def news_page(refresh: bool = False) -> dict:
    """The News page. A copy read in the last few minutes is shown as is. An older one is shown at once, with its
    age and without its prices, while a newer one is read. With nothing usable saved, the page waits for the read."""
    from tracker import newsfeed
    now = clock.now_ny()
    recent = newsfeed.fresh()
    if recent:
        if refresh:
            NEWS_REFRESH.start()
        return {**recent, "refreshing": NEWS_REFRESH.running}
    old = newsfeed.saved(now)
    if refresh or not old or not NEWS_REFRESH.failed_lately:
        NEWS_REFRESH.start()
    if old:
        return {**old, "refreshing": NEWS_REFRESH.running}
    NEWS_REFRESH.wait(STATE_TIMEOUT_S)
    return newsfeed.fresh() or {"error": "news unavailable"}


class Job:
    """One track.py run at a time, its output kept line by line for the browser to poll."""

    def __init__(self, action: str, cmd: list[str], env: dict):
        self.id = secrets.token_hex(6)
        self.action = action
        self.lines: list[str] = []
        self.code: Optional[int] = None
        self._proc = subprocess.Popen(cmd, cwd=str(APP_ROOT), env=env, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self._proc.stdout:
            if len(self.lines) < JOB_LINES_MAX:
                self.lines.append(line.rstrip("\n"))
        self.code = self._proc.wait()

    @property
    def done(self) -> bool:
        return self.code is not None


JOBS: dict = {}
JOB_LOCK = threading.Lock()


def start_job(action: str, params: dict, practice_now: Optional[str]) -> Job:
    if not isinstance(params, dict):
        raise BadInput("params must be a JSON object")
    args = build_args(action, params)
    cmd, env = command(args, practice_now)
    with JOB_LOCK:
        if any(not j.done for j in JOBS.values()):
            raise RuntimeError("another step is still running; wait for it to finish")
        job = Job(action, cmd, env)
        JOBS.clear()
        JOBS[job.id] = job
    return job


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "TraderTracker"

    timeout = REQUEST_TIMEOUT_S   # a client that stalls mid-request is dropped
    server_version = "trader-tracker"   # no Python or library versions in the Server header
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:  # keep the terminal quiet
        return

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):   # blocks DNS-rebinding pages from other sites
            return False
        # browsers label every request; only this app's own pages (or you typing the address) may use it
        return self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none")

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin == "http://" + (self.headers.get("Host") or "")

    def _send(self, code: int, body: bytes, ctype: str, csp: Optional[str] = None, frame_self: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Frame-Options", "SAMEORIGIN" if frame_self else "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("Permissions-Policy", PERMISSIONS)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: object) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    def _stream(self, q: dict) -> None:
        """Server-Sent Events: snapshots (or what was missed), then changes, with a ping every 15 s."""
        topics = hub.parse_topics(q.get("topics") or "")
        if topics is None:
            return self._json(400, {"error": "topics: one or more of " + ", ".join(hub.TOPICS)})
        sub = HUB.subscribe(topics)
        if sub is None:
            return self._json(503, {"error": "too many open live pages; this one will check on a timer"})
        try:
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"),
                         ("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
                         ("Referrer-Policy", "no-referrer"), ("Cross-Origin-Resource-Policy", "same-origin"),
                         ("Permissions-Policy", PERMISSIONS), ("X-Accel-Buffering", "no")):
                self.send_header(k, v)
            self.end_headers()
            last = self.headers.get("Last-Event-ID") or q.get("last") or ""
            first = HUB.resume(last, topics) if last else HUB.snapshot(topics)
            self.wfile.write(b"retry: 5000\n\n" + b"".join(hub.frame(e) for e in first))
            self.wfile.flush()
            while not STREAM_STOP.is_set():
                events_, snap = sub.take(hub.HEARTBEAT_S)
                if snap:
                    events_ = HUB.snapshot(topics)
                out = b"".join(hub.frame(e) for e in events_) or (hub.frame(comment="ping") + b"event: ping\ndata: {}\n\n")
                self.wfile.write(out)
                self.wfile.flush()
        except (OSError, ValueError):
            pass   # the page closed or the socket timed out: nothing to answer
        finally:
            HUB.unsubscribe(sub)

    def _practice_now(self, value: object) -> Optional[str]:
        return matching(value, NOW_RE, "practice time", required=False)

    def do_GET(self) -> None:
        self._safely(self._get)

    def do_POST(self) -> None:
        self._safely(self._post)

    def _safely(self, handler) -> None:
        """Any surprise error: log it here, answer a plain 500 with no details, never a traceback to the page."""
        try:
            handler()
        except (BrokenPipeError, ConnectionResetError):
            pass   # the page went away mid-answer
        except Exception:
            log.exception("unexpected error on %s %s", self.command, self.path.split("?")[0][:80])
            try:
                self._json(500, {"error": "something went wrong; details are in the Health page"})
            except OSError:
                pass

    def _refuse(self, why: str) -> None:
        """403, and a warning on the Health page (at most one per reason a minute, so a flood can't fill the log)."""
        security_event(why, self.command, self.path)
        self._json(403, {"error": "forbidden"})

    def _get(self) -> None:
        if not self._host_ok():
            return self._refuse("other host or website")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in PAGES:
                nonce = secrets.token_urlsafe(16)
                html = PAGES[url.path].read_text().replace("__TOKEN__", TOKEN).replace("__NONCE__", nonce)
                framed = url.path in FRAMEABLE
                csp = CSP % (nonce, "'self'" if framed else "'none'")
                return self._send(200, html.encode(), "text/html; charset=utf-8", csp=csp, frame_self=framed)
            if url.path == "/api/state":
                out = run_quick(["state"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "state unavailable"})
            if url.path == "/api/signals":
                out = run_quick(["signals"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "signals unavailable"})
            if url.path == "/api/ticket":
                out = run_quick(["ticket", "--json"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "trade card unavailable"})
            if url.path == "/api/news":
                return self._json(200, news_page(q.get("refresh") == "1"))
            if url.path == "/api/live":
                return self._json(200, LIVE.snapshot() if LIVE else {"error": "live alerts are off", "agents": [], "alerts": [],
                                                                     "yahoo": netguard.status()})
            if url.path == "/api/stream":
                return self._stream(q)
            if url.path == "/api/flow":
                return self._json(200, flow_page(q))
            if url.path == "/api/plays":
                return self._json(200, plays_page(q))
            if url.path == "/api/candles":
                return self._json(*candles_page(q))
            if url.path == "/api/desk-options":
                return self._json(*desk_options_page(q))
            if url.path == "/api/last-close":
                return self._json(*liveapi.last_close_page(q))
            if url.path == "/api/desk-context":
                return self._json(*liveapi.context(q))
            if url.path == "/api/strikes":
                return self._json(*liveapi.strikes_page(q, rules()))
            if url.path == "/api/alerts":
                return self._json(*alerts_page(q))
            if url.path == "/api/iv-term":
                from tracker import ivterm
                return self._json(200, ivterm.get(q.get("symbol") or ""))
            if url.path == "/api/sources":
                return self._json(200, sources_page())
            if url.path == "/api/calendar":
                return self._json(200, calendar_page())
            if url.path == "/api/alert-settings":
                return self._json(200, {"settings": deskalerts.settings(rules()), "lead_choices": list(deskalerts.LEAD_CHOICES)})
            if url.path == "/api/catalysts":
                return self._json(*catalysts_page())
            if url.path == "/api/trade-template":
                from tracker import tradeadd
                return self._json(200, {"columns": tradeadd.COLUMNS, "csv": tradeadd.TEMPLATE, "max_rows": tradeadd.MAX_ROWS})
            if url.path == "/api/journal":
                return self._json(*journal_page())
            if url.path == "/api/days":
                return self._json(*days_page(q))
            if url.path == "/api/brief":
                return self._json(200, liveapi.brief_page(rules()))
            if url.path in ("/api/results-stats", "/api/trade", "/api/recap"):
                fn = {"/api/results-stats": results_page, "/api/trade": trade_page, "/api/recap": recap_page}[url.path]
                code, out = fn(q)
                return self._json(code, out)
            if url.path == "/api/orb":
                r = rules()
                return self._json(200, served(orbdata.page(q.get("symbol") or "SPY", int(r.get("or_minutes") or 30),
                                                           float(r.get("chase_limit_pct") or 1.0))))
            if url.path == "/api/lean":
                return self._json(200, lean_payload())
            if url.path == "/api/commentary":
                return self._json(200, story_payload())
            if url.path == "/api/engine-scores":
                return self._json(200, served(enginescore.page()))
            if url.path == "/api/levels":
                return self._json(*levels_page(q))
            if url.path == "/api/sectors":
                return self._json(200, liveapi.sectors_page())
            if url.path == "/api/held-options":
                return self._json(200, liveapi.held_page(rules()))
            if url.path == "/api/health":
                return self._json(200, {**liveapi.health_page(LIVE), "refused": refused_counts()})
            if url.path == "/api/events":
                return self._json(200, liveapi.events_page())
            if url.path == "/api/today":
                out = run_quick(["today", "--json"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "today unavailable"})
            if url.path == "/api/insights":
                out = run_quick(["insights", "--json"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "insights unavailable"})
            if url.path == "/api/setups":
                out = run_quick(["setups", "--json"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "setup test unavailable"})
            if url.path == "/api/review":
                out = run_quick(["review", "--json"], self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "review unavailable"})
            if url.path == "/api/options":
                out = run_quick(options_args(q), self._practice_now(q.get("now")))
                return self._json(200, json.loads(out) if out.strip() else {"error": "options unavailable"})
            if url.path.startswith("/static/") and url.path[8:] in STATIC:
                return self._send(200, STATIC[url.path[8:]].read_bytes(), "text/javascript; charset=utf-8")
            if url.path == "/api/panels":
                out = run_quick(["panels"], self._practice_now(q.get("now")))
                return self._send(200, out.encode(), "text/html; charset=utf-8")
            m = re.match(r"^/api/job/([0-9a-f]{12})$", url.path)
            if m:
                job = JOBS.get(m.group(1))
                if not job:
                    return self._json(404, {"error": "no such job"})
                start = matching(q.get("from", "0") or "0", OFFSET_RE, "job offset")
                start = int(start)
                return self._json(200, {"lines": job.lines[start:], "next": len(job.lines), "done": job.done, "code": job.code})
        except (BadInput, flow.FlowError, plays.PlayError) as e:
            return self._json(400, {"error": str(e)})
        except ValueError:
            return self._json(500, {"error": "could not read the tracker state"})
        self._json(404, {"error": "not found"})

    def _post(self) -> None:
        token = self.headers.get("X-Token") or ""
        if not self._host_ok():
            return self._refuse("other host or website")
        if not self._origin_ok():
            return self._refuse("other origin")
        if not secrets.compare_digest(token.encode(), TOKEN.encode()):
            return self._refuse("wrong or missing token")
        raw_len = self.headers.get("Content-Length") or "0"
        if not raw_len.isdigit():
            return self._json(400, {"error": "bad length"})
        length = int(raw_len)
        if length > (IMPORT_MAX_BODY if self.path == "/api/trade-import" else MAX_BODY):
            return self._json(413, {"error": "too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise BadInput("expected a JSON object")
            audit_post(self.path, body)
            if self.path == "/api/held-option":
                return self._json(200, liveapi.held_change(body, rules()))
            if self.path == "/api/skip":
                return self._json(200, liveapi.skip_change(body))
            if self.path == "/api/practice/reset":
                seed_practice(reset=True)
                return self._json(200, {"ok": True})
            if self.path == "/api/monitor":
                out = run_quick(monitor_args(body), self._practice_now(body.get("now")))
                data = json.loads(out) if out.strip() else {"error": "watchlist unavailable"}
                return self._json(400 if "error" in data else 200, data)
            if self.path == "/api/callouts":
                out = run_quick(callout_args(body), self._practice_now(body.get("now")))
                data = json.loads(out) if out.strip() else {"error": "levels unavailable"}
                return self._json(400 if "error" in data else 200, data)
            if self.path in ("/api/trade-add", "/api/trade-import"):
                return self._json(*trade_add_change(self.path, body))
            if self.path == "/api/trade-remove":
                return self._json(*trade_remove_change(body))
            if self.path == "/api/flow":
                return self._json(200, flow_change(body))
            if self.path == "/api/plays":
                return self._json(200, plays_change(body))
            if self.path == "/api/alert-settings":
                return self._json(200, {"settings": deskalerts.save_settings(body.get("settings"))})
            if self.path == "/api/test-sound":
                return self._json(200, deskalerts.test_sound(livestream.play))
            if self.path != "/api/run":
                return self._json(404, {"error": "not found"})
            job = start_job(str(body.get("action", "")), body.get("params") or {}, self._practice_now(body.get("now")))
            return self._json(200, {"job": job.id})
        except BadInput as e:
            return self._json(400, {"error": str(e)})
        except ValueError as e:  # bad JSON, or a follow handle/ticker refused by follows.validate
            return self._json(400, {"error": str(e) or "bad request"})
        except RuntimeError as e:
            return self._json(409, {"error": str(e)})


SECURITY_LOG_EVERY_S = 60
REFUSED: dict = {}          # reason -> {"count", "last_logged"}
REFUSED_LOCK = threading.Lock()


def security_event(why: str, method: str, path: str) -> None:
    """Count a refused request; log a warning (shown on the Health page) at most once a minute per reason."""
    now = time.time()
    with REFUSED_LOCK:
        rec = REFUSED.get(why, {"count": 0, "last_logged": 0.0})
        due = now - rec["last_logged"] >= SECURITY_LOG_EVERY_S
        REFUSED[why] = {"count": rec["count"] + 1, "last_logged": now if due else rec["last_logged"]}
        count = REFUSED[why]["count"]
    if due:
        log.warning("refused %s %s: %s (%d so far)", method, path.split("?")[0][:60], why, count)


def refused_counts() -> dict:
    with REFUSED_LOCK:
        return {k: v["count"] for k, v in REFUSED.items()}


AUDIT_SKIP = ("/api/held-option", "/api/skip")   # these write their own, more exact, change-log line


def audit_post(path: str, body: dict) -> None:
    """One change-log line per change made through the app (trader/audit.jsonl)."""
    if path in AUDIT_SKIP:
        return
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    if path == "/api/run":
        detail = {"action": body.get("action"), **params}
    elif path == "/api/trade-import":
        detail = {"csv_lines": str(body.get("csv") or "").count("\n")}
    else:
        detail = {k: v for k, v in body.items() if k != "now"}
    try:
        secure.audit("POST " + path[:40], detail)
    except OSError as e:
        log.warning("audit log: %r", e)


def send_desk_alerts(alerts: list) -> None:
    """Through the live watcher when it runs (privacy, the alerts log, the bell); else a banner and the log."""
    if LIVE:
        LIVE.fire(alerts)
        return
    hide = bool(rules().get("notify_privacy"))
    for a in alerts:
        ok = livestream.notify(livestream.private(a) if hide else a)
        append_jsonl(livestream.ALERT_LOG, {"date": clock.now_ny().date().isoformat(), "at": clock.now_ny().strftime("%H:%M:%S"),
                                            **a._asdict(), "banner": ok, "spoken": None})


def desk_checker() -> "deskalerts.Checker":
    from tracker import held, leanline, liveapi, monitor, newsfeed
    def board() -> list[str]:
        today = clock.now_ny().date().isoformat()
        return [s for s, _ in monitor.board_symbols(today, monitor.positions(today))]
    def levels(sym, now):
        saved = (read_json(keylevels._path(now.date().isoformat())) or {}).get(sym)
        return keylevels.get(sym, now) if saved and not saved.get("error") else None
    sources = {"events": events.all_events, "board": board,
               "earnings": lambda: earnings_rows(newsfeed),
               "held": lambda: held.load()["open"], "mark": liveapi._mark, "market_open": livestream.market_open,
               "levels": levels, "lean": lambda now: leanline.page(int(rules().get("or_minutes") or 30), now)}
    return deskalerts.Checker(rules, send_desk_alerts, sources)


EARNINGS_REFRESH_S = 6 * 3600
EARNINGS_WAIT_S = 45   # the calendar's longest wait for a first news read; the read itself carries on


def earnings_rows(newsfeed) -> list[dict]:
    """The News page's earnings list, counted from today. When it is over 6 hours old a newer one is read in the
    background (no need to open News); only with nothing saved does this wait for it."""
    hit = read_json(newsfeed.CACHE) or {}
    if time.time() - float(hit.get("at") or 0) > EARNINGS_REFRESH_S and not NEWS_REFRESH.failed_lately:
        NEWS_REFRESH.start()
        if not hit.get("data"):
            NEWS_REFRESH.wait(EARNINGS_WAIT_S)
            hit = read_json(newsfeed.CACHE) or {}
    return newsfeed.earnings_now((hit.get("data") or {}).get("earnings") or [], clock.now_ny())


DESK_ALERTS_RUN: dict = {}


HUB = hub.Hub()
STREAM_STOP = threading.Event()   # set at shutdown so open streams end


def _today_payload() -> dict:
    out = run_quick(["today", "--json"], None)
    return json.loads(out) if out.strip() else {"error": "today unavailable"}


def lean_payload() -> dict:
    """/api/lean: today's lean, with lean v2 beside it as "v2" (None when it can't be worked out; the lean itself
    is never held up or changed by it)."""
    out = served(leanline.page(int(rules().get("or_minutes") or 30)))
    try:
        v2 = leanv2.live(out, TRADER, verdict=enginescore.cached_verdict("lean_v2"))
    except Exception as e:  # noqa: BLE001 - v2 is a side line; the lean must still answer
        log.warning("lean v2: %r", e)
        v2 = None
    return {**out, "v2": v2}


def story_payload() -> dict:
    """/api/commentary and the hub's story topic: today's plain-word timeline, brought up to now."""
    return commentary.page(or_minutes=int(rules().get("or_minutes") or 30))


def hub_producers() -> dict:
    """The Desk's feeds at the same pace the page used to poll them; each is the exact payload of its endpoint."""
    return {
        "live": (5, lambda: LIVE.snapshot() if LIVE else {"error": "live alerts are off", "agents": [], "alerts": [],
                                                          "yahoo": netguard.status()}),
        "held": (15, lambda: liveapi.held_page(rules())),
        "today": (60, _today_payload),
        "lean": (60, lean_payload),
        "story": (60, story_payload),
        "ctx": (60, lambda: liveapi.context({"symbols": "SPY"})[1]),
    }


def start_hub(stop) -> None:
    hub.start_tickers(HUB, hub_producers(), time.monotonic, stop, log)


def desk_alerts_loop(stop, every_s: int = 60) -> None:
    checker = desk_checker()
    while not stop.wait(every_s):
        try:
            checker.run_once(clock.now_ny())
            DESK_ALERTS_RUN["at"] = time.time()
        except Exception as e:  # noqa: BLE001 - the loop keeps going
            log.warning("desk alerts: %r", e)


def _mtime(path) -> Optional[float]:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _newest(folder, pattern: str) -> Optional[float]:
    times = [t for t in (_mtime(f) for f in folder.glob(pattern)) if t] if folder.exists() else []
    return max(times) if times else None


def _iso_epoch(v) -> Optional[float]:
    try:
        return dt.datetime.fromisoformat(v).timestamp() if v else None
    except (TypeError, ValueError):
        return None


def sources_page() -> dict:
    """Sources & freshness: every feed with its own update time (sources.collect)."""
    from tracker import flow, newsfeed, playscan, sources
    now = clock.now_ny()
    today, t = now.date().isoformat(), time.time()
    is_open = livestream.market_open(now)
    yahoo = netguard.status()
    pushback = " · Yahoo is pushing back: reads paused %d s" % yahoo["seconds_left"] if yahoo.get("cooling") else ""
    live_at = (LIVE.status.get("last_tick") if LIVE else None)
    lean = {}
    try:
        lean = leanline.page(int(rules().get("or_minutes") or 30), now)
    except Exception as e:  # noqa: BLE001 - shown as unavailable
        log.info("sources: lean: %r", e)
    saved = read_json(keylevels._path(today)) or {}
    news = read_json(newsfeed.CACHE) or {}
    own_events = TRADER / "events.json"
    readings = [
        ("Market strip", "Live prices (stream)", live_at, 60,
         "" if LIVE else "The live watcher isn't running in this app.", bool(LIVE)),
        ("Market strip", "VIX (Yahoo, about a minute old)", _mtime(TRADER / "cache" / "^VIX-1d-live.json"), 300, pushback.lstrip(" ·")),
        ("Index lean and tape", "SPY / QQQ 5-minute bars (delayed)", _iso_epoch((lean.get("freshness") or {}).get("as_of")), 15 * 60, ""),
    ]
    for sym in keylevels.INDEXES:
        card = saved.get(sym) if isinstance(saved.get(sym), dict) else {}
        built = _iso_epoch(card.get("built")) if card and not card.get("error") else None
        readings.append(("Key levels", "%s levels (open interest, estimated)" % sym, built, 24 * 3600,
                         "built %s ET" % card["built"][11:16] if built else ""))
    readings += [
        ("Options flow and plays", "Option flow collector (Yahoo chains, about 15 min behind)",
         _newest(flow.FLOW_DIR / today, "*.jsonl"), 5 * 60, ""),
        ("Options flow and plays", "Play finder log", _mtime(playscan.LOG_DIR / ("%s.jsonl" % today)), 30 * 60,
         "writes only when there is flow to check"),
        ("Headlines and earnings", "Headlines and earnings list", float(news["at"]) if news.get("at") else None, 6 * 3600,
         "refreshed when News opens, and every 6 hours for earnings alerts"),
        ("Calendar", "Built-in release dates (through %s)" % events.RULE_TO.isoformat(), _mtime(Path(events.__file__)), None,
         "official schedules, checked when the tracker is updated"),
        ("Alerts", "Desk alert checks (once a minute)", DESK_ALERTS_RUN.get("at"), 180, ""),
    ]
    if own_events.exists():
        readings.append(("Calendar", "Your own events (trader/events.json)", _mtime(own_events), None, ""))
    return {**sources.collect(readings, t, is_open), "checked": now.isoformat(timespec="seconds")}


def calendar_page() -> dict:
    from tracker import calview, newsfeed
    now = clock.now_ny()
    today = now.date().isoformat()
    try:
        board = {s for s, _ in monitor.board_symbols(today, monitor.positions(today))}
    except (OSError, ValueError) as e:
        log.warning("calendar: board: %s", e)
        board = set()
    return calview.page(now, events.all_events(), earnings_rows(newsfeed), board)


def rules() -> dict:
    return {**(read_json(TRADER / "config.json") or {}), **(read_json(TRADER / "tracker.json") or {})}


class Server(ThreadingHTTPServer):
    """The default listen queue holds only 5 waiting connections; the desk opens many at once (options, candles,
    context for every card), and macOS resets the ones that don't fit (ERR_CONNECTION_RESET)."""
    request_queue_size = 128
    daemon_threads = True


def serve(port: int, open_browser: bool = True, live=None) -> int:
    global LIVE
    LIVE = live
    health.capture_warnings()
    httpd = Server(("127.0.0.1", port), Handler)
    url = "http://127.0.0.1:%d/" % port
    print("Trader Tracker app: %s  (Ctrl+C to stop)" % url)
    if open_browser:
        webbrowser.open(url)
    stop_flow = COLLECTOR.start(playscan.on_poll)   # option flow + plays, once a minute during market hours
    threading.Thread(target=keylevels.run_retries, args=(stop_flow,), daemon=True, name="levels-retry").start()
    threading.Thread(target=desk_alerts_loop, args=(stop_flow,), daemon=True, name="desk-alerts").start()
    start_hub(stop_flow)
    from tracker import awake      # no idle sleep 9:00-4:15 on trading days ("keep_awake": false turns it off)
    threading.Thread(target=awake.run, args=(stop_flow, lambda: rules().get("keep_awake", True) is not False),
                     daemon=True, name="keep-awake").start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        stop_flow.set()
        STREAM_STOP.set()
        for s in list(HUB.subs):
            s.wake()
        httpd.server_close()
    return 0
