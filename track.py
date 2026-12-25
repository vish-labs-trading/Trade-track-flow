#!/usr/bin/env python3
"""Trader Tracker: one command line over the 11 Day-trade-skill tools.

    python3 track.py status                 # clock, entry window, today's limits used
    python3 track.py morning                # scan, focus list, news, Congress filings, earnings
    python3 track.py orb                    # after 10:05: which focus charts broke their opening range
    python3 track.py plan TSLA              # entry -> exit -> time machine -> size -> risk -> alerts -> ticket
    python3 track.py watch                  # alerts + entries + followed ideas (run on a /loop)
    python3 track.py follow add @handle TSLA "note"   |  follow list  |  follow check
    python3 track.py journal add ... | journal sync | journal stats
    python3 track.py dashboard              # build trader/dashboard.html and open it
    python3 track.py vix [TSLA NVDA]        # how each ticker moves with the VIX (20/60-day correlation)
    python3 track.py signals [TSLA NVDA]    # BUY / SELL / WAIT signals with volume flow, as JSON
    python3 track.py monitor paste --for week < list.txt   # any format; also monitor add|remove|list|clear

It never places an order. Orders go through trader-broker in the Claude chat, with your yes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

from tracker import accounts, clock, focus, follows, journal
from tracker.skills import TRADER, append_jsonl, read_json, read_jsonl, run, run_json, write_json

CONFIG = TRADER / "config.json"
TRACKER_CFG = TRADER / "tracker.json"
FOCUS = TRADER / "focus.json"
FOLLOWS = TRADER / "follows.json"
JOURNAL = TRADER / "journal.json"
PLANS = TRADER / "history" / "plans.jsonl"
ACCOUNTS = TRADER / "accounts.json"
SCORECARDS = TRADER / "scorecards.json"
SIGNALS = TRADER / "signals.json"
CALLOUTS = TRADER / "callouts.json"
MAX_POST_LEN = 1000
TRACKER_DEFAULTS = {"or_minutes": 30, "open_or_minutes": 5, "target": "2R", "stop": "or-mid", "chase_limit_pct": 1.0,
                    "focus_size": 8, "congress": ["pelosi"]}


def load_config() -> dict:
    cfg = read_json(CONFIG)
    if not cfg:
        sys.exit("No trader/config.json. Copy ~/.claude/skills/trader-budget/config.example.json there first.")
    return cfg


def load_tracker_cfg() -> dict:
    return {**TRACKER_DEFAULTS, **(read_json(TRACKER_CFG) or {})}


def header(text: str) -> None:
    print("\n== %s %s" % (text, "=" * max(0, 60 - len(text))))


def now_args(pinned: Optional[str]) -> list[str]:
    return ["--now", pinned] if pinned else []


def session_or_minutes(now: dt.datetime) -> int:
    """The opening range the current session trades: 5 min in the opening hour, else the usual 30."""
    from tracker import sessions
    return sessions.or_minutes(sessions.session_at(now.hour * 60 + now.minute), load_tracker_cfg())


def session_info(symbol: str, session: str, now: dt.datetime) -> dict:
    """The session's setup and notes with today's context for this stock, plus power-hour levels."""
    from tracker import bars, sessions, signals, timeframes
    date, minute = now.date().isoformat(), now.hour * 60 + now.minute
    try:
        rows = bars.intraday(symbol, date)
    except bars.BarsError:
        rows = []
    today = signals.completed(rows, date, minute)
    vw = signals.vwap_series(today)
    history = signals.prior_days(rows, date)
    prev = signals.last_close(history)
    tfs = timeframes.analyze([b for day in history for b in day] + today)
    return {**sessions.describe(session, today, vw, prev),
            "timeframes": {"5m": (tfs["5m"] or {}).get("text"), "15m": (tfs["15m"] or {}).get("text"),
                           "summary": tfs["summary"], "agree": tfs["agree"]},
            "power": sessions.power_levels(today, vw) if session == "power" else None}


def today_usage(today: str) -> dict:
    """Entries placed today and the max loss they put at risk (from trader-broker's log)."""
    orders = (read_json(TRADER / "state" / "broker.json") or {}).get("orders", [])
    placed = [o for o in orders if o.get("date") == today and o.get("status") == "placed"
              and o.get("kind") == "entry"]
    return {"entries": len(placed), "loss_at_risk": round(sum(o.get("max_loss") or 0 for o in placed), 2)}


def quote(symbol: str) -> Optional[dict]:
    """Delayed quote via trader-alerts; returns {price, prev_close} or None."""
    run("alerts", ["quote", symbol, "--write"], echo=False, timeout=60)
    prices = read_json(TRADER / "prices.json") or {}
    price = (prices.get("prices") or {}).get(symbol)
    if price is None:
        return None
    return {"price": price, "prev_close": ((prices.get("detail") or {}).get(symbol) or {}).get("prev_close")}


# ---------------------------------------------------------------- status

def cmd_status(a: argparse.Namespace) -> int:
    cfg = load_config()
    now = clock.now_ny(a.now)
    _, out = run("alerts", ["clock"] + now_args(a.now), echo=False)
    state, sentence = clock.window_state(now, cfg)
    use = today_usage(now.date().isoformat())
    print(clock.market_line(out))
    print(sentence)
    print("Today: %d of %d trades, $%.2f of $%.0f daily loss at risk. Max loss a trade $%.0f. Alpaca %s."
          % (use["entries"], cfg["max_trades_per_day"], use["loss_at_risk"], cfg["max_daily_loss_usd"],
             cfg["max_loss_per_trade_usd"], "paper per config (not verified)" if cfg.get("paper", True) else "LIVE"))
    if use["entries"] >= cfg["max_trades_per_day"]:
        print("You are at your trade limit for today. trader-risk will block any new entry.")
    plan = read_json(TRADER / "plan.json")
    if plan and plan.get("date") == now.date().isoformat():
        print("Plan: %s entry %.2f, stop %.2f, target %.2f, flat by %s."
              % (plan["symbol"], plan["entry"], plan["stop"], plan["target"], plan["flat_by"]))
    return 0


# ---------------------------------------------------------------- morning

def cmd_morning(a: argparse.Namespace) -> int:
    cfg, tcfg = load_config(), load_tracker_cfg()
    header("Clock (trader-alerts)")
    run("alerts", ["clock"])
    run("alerts", ["add", "--opening-bell"], echo=False)
    if not a.skip_scan:
        header("Scan (trader-scanner)")
        if not (TRADER / "universe.txt").exists():
            run("scanner", ["universe"])
        scan_args = ["daily", "--show", "10"] + (["--symbols", a.symbols] if a.symbols else [])
        run("scanner", scan_args)
    header("Focus list (your budget, long setups only)")
    ideas = [i["symbol"] for i in (read_json(FOLLOWS) or {}).get("ideas", []) if i.get("status") != "skipped"
             and i.get("date") == clock.now_ny().date().isoformat()]
    picked = focus.pick(read_json(TRADER / "watchlist.json"), cfg, ideas, tcfg["focus_size"])
    write_json(FOCUS, {**picked, "date": clock.now_ny().date().isoformat()})
    for h in picked["hits"]:
        print("  %-6s %-10s %s" % (h["symbol"], ("$%.2f" % h["price"]) if h["price"] else "", ", ".join(h["setups"]) or h["why"]))
    print("Priced at or under $%.2f so your budget buys %d+ whole shares." % (picked["max_price"], focus.MIN_SHARES))
    symbols = [h["symbol"] for h in picked["hits"]]
    if not symbols:
        print("Nothing on the focus list today. That is a fine answer: no trade is a position too.")
        return 0
    morning_news(symbols)
    morning_congress(tcfg, symbols)
    header("Last reported quarter (trader-analyst, SEC filings)")
    run("analyst", symbols[:3] + ["--no-filings", "--quarters", "2", "--metrics", "trader/metrics.json"])
    header("Dashboard")
    return cmd_dashboard(a)


def morning_news(symbols: list[str]) -> None:
    header("News (trader-news)")
    data = run_json("news", ["--tickers"] + symbols + ["--hours", "18"]) or {}
    write_json(TRADER / "news_latest.json", data)
    for m in data.get("moves", []):
        if m.get("moving"):
            print("  MOVING %s %+.2f%% vs yesterday's close" % (m["ticker"], m["pct"]))
    flagged = [i for i in data.get("items", []) if i.get("tags") or i.get("kind") == "filing"]
    for i in flagged[:12]:
        print("  %-5s [%s] %s" % (i.get("ticker"), ",".join(i.get("tags") or [i.get("kind")]), i.get("title")))
    print("%d new item(s), %d tagged. Headlines are leads: open the story before acting on one."
          % (len(data.get("items", [])), len(flagged)))


def morning_congress(tcfg: dict, symbols: list[str]) -> None:
    header("Congress trades (trader-pelosi)")
    args = ["new", "--tickers"] + symbols
    for m in tcfg["congress"]:
        args += ["--member", m]
    code, out = run("pelosi", args)
    if code == 1:
        print("No new filings from %s." % ", ".join(tcfg["congress"]))
    rows = run_json("pelosi", ["index", "--since", (clock.now_ny().date().replace(day=1)).isoformat(), "--limit", "15"])
    write_json(TRADER / "pelosi_latest.json", rows or [])
    print("Filings are public and up to 45 days late: a reason to look at a chart, never a setup.")


# ---------------------------------------------------------------- intraday

def cmd_orb(a: argparse.Namespace) -> int:
    tcfg = load_tracker_cfg()
    src = str(FOCUS) if FOCUS.exists() and not a.all else None
    args = ["orb", "--or-minutes", session_or_minutes(clock.now_ny(a.now)), "--no-write"] + now_args(a.now)
    if src:
        args += ["--watchlist", "trader/focus.json"]
    code, _ = run("scanner", args)
    print("A hit is a chart that matched a rule. Next: track.py plan SYMBOL for the one you pick.")
    return code


def cmd_plan(a: argparse.Namespace) -> int:
    cfg, tcfg = load_config(), load_tracker_cfg()
    sym = a.symbol.upper()
    now = clock.now_ny(a.now)
    state, sentence = clock.window_state(now, cfg)
    if state != "open":
        print(sentence)
        print("Planning anyway so you can see the numbers; trader-risk will block an entry outside the window.")
    from tracker import sessions
    session = a.session or sessions.session_at(now.hour * 60 + now.minute)
    info = session_info(sym, session, now)
    write_json(TRADER / "session.json", {"date": now.date().isoformat(), "symbol": sym,
                                          **{k: v for k, v in info.items() if k != "power"}})
    header("Session: %s, %s (%s)" % (info["label"], info["span"], info["setup"]))
    for line in info["notes"]:
        print("- " + line)
    header("Timeframes: 5-min and 15-min")
    for key in ("5m", "15m"):
        if info["timeframes"][key]:
            print("- " + info["timeframes"][key])
    print(info["timeframes"]["summary"])
    header("1. Entry (trader-entry)")
    entry_args = ["check", sym, "--or-minutes", sessions.or_minutes(session, tcfg), "--write"] + now_args(a.now)
    power_stop = None
    if a.level:
        entry_args += ["--setup", "level", "--level", a.level]
    elif session == "power":
        if not info["power"]:
            print("No power-hour levels yet: the day's high before 15:00 isn't set. Plan it after 15:00.")
            return 1
        entry_args += ["--setup", "level", "--level", info["power"]["level"]]
        power_stop = "price:%s" % info["power"]["stop"]
    run("entry", entry_args)
    entry = read_json(TRADER / "entry.json") or {}
    if entry.get("status") != "triggered":
        note_attempt(now, sym, "waiting", "no breakout yet: %s." % (entry.get("reason") or entry.get("status") or "waiting"))
        print("No entry yet, so no plan. Waiting is the job: run track.py watch, or this again after the next bar.")
        return 1
    chase = None if a.now else chased(sym, entry["price"], tcfg["chase_limit_pct"])
    if chase:
        note_attempt(now, sym, "chased", chase)
        return 1
    note_attempt(now, sym, "planned", "")
    header("2. Exit plan (trader-exit)")
    stop = a.stop or ("price:%s" % a.stop_price if a.stop_price else power_stop or tcfg["stop"])
    code, _ = run("exit", ["plan", "--stop", stop, "--target", a.target or tcfg["target"], "--write"] + now_args(a.now))
    if code != 0:
        return code
    header("3. Time machine (trader-timemachine)")
    run("timemachine", ["run", "--until", cfg.get("flat_by", "15:55"), "--write"] + now_args(a.now))
    archive_plan()
    header("4. Size (trader-budget)")
    code, _ = run("budget", ["--write"] + now_args(a.now))
    if code != 0:
        print("No order. The reason is above; that is the rules doing their job.")
        return code
    header("5. Risk check (trader-risk)")
    write_day_lock(now)
    code, _ = run("risk", now_args(a.now))
    if code != 0:
        print("BLOCKED. Nothing goes to the broker.")
        print_card(a.now)
        return code
    header("6. Alerts (trader-alerts)")
    run("alerts", ["add", "--from-plan"])
    header("7. Ticket (trader-broker)")
    run("broker", ["show"] + now_args(a.now))
    print("\nTo place it: in Claude, say \"place order 1\". trader-broker asks for your yes, then Claude's"
          " Allow once card asks again. This tool never places orders.")
    cmd_dashboard(argparse.Namespace(no_open=True, now=a.now))
    print_card(a.now)
    return 0


def trade_card(now_pinned: Optional[str]) -> dict:
    from tracker import ticket
    c = _trade_card(now_pinned)
    if c.get("verdict") == "NO PLAN":
        return c
    now = clock.now_ny(now_pinned)
    today = now.date().isoformat()
    shares = float(c.get("shares") or 0)
    risk = round(shares * float(c["risk_per_share"]), 2) if c.get("risk_per_share") is not None else None
    return with_habits(c, habit_cfg(), today_lock(today, now), c.get("setup"), risk, False, c.get("stop") is not None)


def _trade_card(now_pinned: Optional[str]) -> dict:
    from tracker import ticket
    return ticket.card(read_json(TRADER / "plan.json"), read_json(TRADER / "orders.json"),
                       read_json(TRADER / "state" / "risk.json"), read_json(TRADER / "timemachine.json"),
                       load_tracker_cfg(), clock.now_ny(now_pinned).date().isoformat(),
                       read_json(TRADER / "session.json"), read_json(TRADER / "entry.json"),
                       read_json(TRADER / "attempt.json"))


def print_card(now_pinned: Optional[str]) -> None:
    from tracker import ticket
    header("THE TRADE (the Trade card tab in the app has it with copy buttons)")
    for line in ticket.text(trade_card(now_pinned)):
        print(line)


def cmd_ticket(a: argparse.Namespace) -> int:
    import json
    from tracker import ticket
    c = trade_card(a.now)
    print(json.dumps(c) if a.json else "\n".join(ticket.text(c)))
    return 0


def note_attempt(now, symbol: str, outcome: str, why: str) -> None:
    """What the last Plan it did (trader/attempt.json), so the trade card can lead with that stock."""
    write_json(TRADER / "attempt.json", {"date": now.date().isoformat(), "symbol": symbol, "outcome": outcome,
                                         "why": why, "at": now.strftime("%H:%M")})


def chased(symbol: str, trigger: float, limit_pct: float) -> Optional[str]:
    """Why the entry is skipped as a chase, or None when the price is still close enough to the trigger."""
    q = quote(symbol)
    if not q:
        print("No fresh quote; trader-risk will measure from the plan's entry.")
        return None
    moved = (q["price"] - trigger) / trigger * 100
    print("Quote now $%.2f, %+.2f%% from the trigger $%.2f." % (q["price"], moved, trigger))
    if moved <= limit_pct:
        return None
    why = ("it broke out at $%.2f but is already $%.2f, %.1f%% past it (your chase limit is %.1f%%). Skipped: buying"
           " here is getting in too high." % (trigger, q["price"], moved, limit_pct))
    print("CHASE: " + why)
    return why


def archive_plan() -> None:
    plan = read_json(TRADER / "plan.json")
    tm = read_json(TRADER / "timemachine.json") or {}
    if not plan:
        return
    mc = tm.get("mc") or {}
    append_jsonl(PLANS, {**plan, "tm": {k: mc.get(k) for k in ("p_target", "p_stop", "p_neither", "avg_R", "seed")},
                         "tm_verdict": tm.get("verdict"), "history": {k: (tm.get("history") or {}).get(k)
                                                                         for k in ("triggered", "target", "stop", "avg_R")}})


def cmd_watch(a: argparse.Namespace) -> int:
    cfg, tcfg = load_config(), load_tracker_cfg()
    now = clock.now_ny(a.now)
    print(clock.window_state(now, cfg)[1])
    header("Alerts")
    run("alerts", ["check"] + now_args(a.now))
    header("Entries on the focus list")
    entries = []
    for h in (read_json(FOCUS) or {}).get("hits", []):
        d = run_json("entry", ["check", h["symbol"], "--or-minutes", session_or_minutes(now)] + now_args(a.now), timeout=60) or {}
        trig = d.get("trigger") or {}
        extra = " at %s $%.2f" % (trig.get("time"), trig.get("price")) if d.get("status") == "triggered" else ""
        print("  %-6s %-10s%s  %s" % (h["symbol"], d.get("status", "no data"), extra, d.get("reason", "")))
        entries.append({"symbol": h["symbol"], "status": d.get("status", "no data"), "time": trig.get("time"),
                        "price": trig.get("price"), "level": d.get("level"), "reason": d.get("reason", "")})
    write_json(SIGNALS, {"date": now.date().isoformat(), "at": now.strftime("%H:%M"), "entries": entries})
    if FOLLOWS.exists():
        header("Followed ideas")
        cmd_follow_check(a)
    return cmd_dashboard(argparse.Namespace(no_open=True, now=a.now))


# ---------------------------------------------------------------- follow

def load_ideas() -> list[dict]:
    return (read_json(FOLLOWS) or {}).get("ideas", [])


def cmd_follow_add(a: argparse.Namespace) -> int:
    ideas = load_ideas()
    q = quote(a.symbol.upper().lstrip("$"))
    try:
        idea = follows.new_idea(ideas, a.handle, a.symbol, a.note or "", q["price"] if q else None, clock.now_ny())
    except ValueError as e:
        print("Not added: %s" % e)
        return 2
    write_json(FOLLOWS, {"ideas": ideas + [idea]})
    print("Logged %s's idea on %s at $%s. It is an idea, not a trade: track.py follow check runs it through"
          " the same rules as everything else." % (idea["handle"], idea["symbol"], idea["price_seen"] or "?"))
    return 0


def cmd_follow_list(a: argparse.Namespace) -> int:
    ideas = load_ideas()
    for i in ideas[-20:]:
        print("  %s  %-16s %-6s %-9s %s" % (i["at"][:16], i["handle"], i["symbol"], i["status"], (i.get("checks") or {}).get("reason", i["note"])))
    for r in follows.by_handle(ideas):
        print("  %-16s %d idea(s), %d were chases by the time you checked, %d triggered an entry"
              % (r["handle"], r["ideas"], r["chasing"], r["triggered"]))
    return 0


def cmd_follow_check(a: argparse.Namespace) -> int:
    tcfg = load_tracker_cfg()
    now = clock.now_ny(getattr(a, "now", None))
    today = now.date().isoformat()
    updated = []
    for i in load_ideas():
        if i.get("date") != today or i["status"] in ("skipped", "traded"):
            updated.append(i)
            continue
        q = quote(i["symbol"])
        d = run_json("entry", ["check", i["symbol"], "--or-minutes", session_or_minutes(now)], timeout=60) or {}
        prev = (q or {}).get("prev_close")
        moving = bool(q and prev and abs(q["price"] - prev) / prev >= 0.03)
        status, reason = follows.verdict(i, (q or {}).get("price"), d.get("status"), moving, tcfg["chase_limit_pct"])
        print("  %-16s %-6s %-9s %s" % (i["handle"], i["symbol"], status, reason))
        updated.append(follows.with_check(i, status, reason, (q or {}).get("price"), now))
    write_json(FOLLOWS, {"ideas": updated})
    return 0


def cmd_follow_skip(a: argparse.Namespace) -> int:
    ideas = [{**i, "status": "skipped"} if i["id"] == a.id else i for i in load_ideas()]
    write_json(FOLLOWS, {"ideas": ideas})
    return 0


# ---------------------------------------------------------------- accounts you copy

def load_accounts() -> list[dict]:
    return (read_json(ACCOUNTS) or {}).get("accounts", [])


def ensure_account(handle: str) -> str:
    h = accounts.norm_handle(handle)
    have = load_accounts()
    if not any(a["handle"].lower() == h.lower() for a in have):
        write_json(ACCOUNTS, {"accounts": have + [{"handle": h, "url": accounts.PROFILE_URL % h[1:],
                                                    "added": clock.now_ny().date().isoformat()}]})
    return h


def cmd_account_add(a: argparse.Namespace) -> int:
    try:
        h = ensure_account(a.handle)
    except ValueError as e:
        print("Not added: %s" % e)
        return 2
    print("Tracking %s (%s). Paste their posts with: track.py account paste %s --text \"...\"" % (h, accounts.PROFILE_URL % h[1:], h))
    return 0


def cmd_account_list(a: argparse.Namespace) -> int:
    ideas = load_ideas()
    for acc in load_accounts():
        n = sum(1 for i in ideas if i["handle"].lower() == acc["handle"].lower())
        print("  %-18s %3d call(s)  %s" % (acc["handle"], n, acc["url"]))
    return 0


def cmd_account_paste(a: argparse.Namespace) -> int:
    from tracker import bars
    text = (sys.stdin.read() if a.text == "-" else a.text or "").strip()[:MAX_POST_LEN]
    now = clock.now_ny(a.now)
    try:
        h = ensure_account(a.handle)
        posted = accounts.parse_posted(a.posted, now)
        calls = accounts.parse_post(text)
    except ValueError as e:
        print("Not logged: %s" % e)
        return 2
    if not calls:
        print("No $TICKER in that post, so nothing to log. Cashtags like $NVDA are how calls are found.")
        return 1
    ideas = load_ideas()
    for c in calls:
        price_posted = None
        if posted:
            try:
                price_posted = bars.price_at(c["symbol"], posted)
            except bars.BarsError as e:
                print("  (no price at the post time for %s: %s)" % (c["symbol"], e))
        q = None if a.now else quote(c["symbol"])
        extra = {**c, "source": "post", "posted_at": posted, "price_posted": price_posted, "post_text": text}
        if c["side"] == "exit":
            ideas = close_open_call(ideas, h, c["symbol"], price_posted or (q or {}).get("price"), posted or now.isoformat(timespec="minutes"))
        idea = follows.new_idea(ideas, h, c["symbol"], text[:120], (q or {}).get("price"), now, extra)
        ideas = ideas + [idea]
        print_call(idea)
        gap = accounts.entry_mismatch(idea)
        if gap is not None:
            print("  CHECK: their entry is %+.1f%% from the market price at that time. Wrong post time, or a typo?" % gap)
    write_json(FOLLOWS, {"ideas": ideas})
    print("Logged. A post is someone else's trade, often after they got in: it still has to pass your own"
          " entry, stop and risk rules (track.py plan SYMBOL).")
    return 0


def close_open_call(ideas: list[dict], handle: str, symbol: str, price: Optional[float], when: str) -> list[dict]:
    """Their exit closes their latest open buy call on that ticker (a new list; nothing edited in place)."""
    idx = next((n for n in range(len(ideas) - 1, -1, -1) if ideas[n]["handle"] == handle and ideas[n]["symbol"] == symbol
                and ideas[n].get("side") == "long" and not ideas[n].get("closed_at")), None)
    if idx is None:
        return ideas
    closed = {**ideas[idx], "closed_at": when, "exit_price": price}
    return ideas[:idx] + [closed] + ideas[idx + 1:]


def print_call(i: dict) -> None:
    parts = ["%s %s %s" % (i["handle"], (i.get("side") or "unclear").upper(), i["symbol"])]
    for k in ("entry", "stop", "target"):
        if i.get(k):
            parts.append("%s %.2f" % (k, i[k]))
    if i.get("price_posted"):
        parts.append("price when posted %.2f" % i["price_posted"])
    if i.get("price_seen"):
        parts.append("now %.2f" % i["price_seen"])
        ref = i.get("price_posted") or i.get("entry")
        if ref:
            parts.append("%+.2f%% since their price" % ((i["price_seen"] - ref) / ref * 100))
    if i.get("options"):
        parts.append("OPTIONS mentioned: tracked as the stock; your config doesn't trade options")
    print("  " + ", ".join(parts))


def cmd_account_score(a: argparse.Namespace) -> int:
    from tracker import bars
    handles = [accounts.norm_handle(a.handle)] if a.handle else [x["handle"] for x in load_accounts()]
    cards = read_json(SCORECARDS) or {}
    for h in handles:
        calls = [i for i in load_ideas() if i["handle"].lower() == h.lower()]
        scored = []
        for c in calls:
            try:
                scored.append(accounts.score_call(c, bars.daily(c["symbol"])))
            except bars.BarsError as e:
                scored.append({**c, "scored": False, "why_not": str(e)})
        card = accounts.scorecard(scored)
        cards = {**cards, h: {"as_of": clock.now_ny().isoformat(timespec="minutes"), "card": card, "calls": scored[-25:]}}
        print_scorecard(h, card)
    write_json(SCORECARDS, cards)
    return 0


def print_scorecard(h: str, c: dict) -> None:
    print("%s: %d call(s), %d scored (buy calls with a price at the post)." % (h, c["calls"], c["scored"]))
    if not c["scored"]:
        print("  Paste posts with --posted so each call has a price to measure from.")
        return
    f = lambda v: "n/a" if v is None else ("%+.2f%%" % v)  # noqa: E731
    r = lambda v: "n/a" if v is None else ("%.0f%%" % v)  # noqa: E731
    print("  Up after 1 day: %s of calls (avg %s). Up after 5 days: %s (avg %s). After 20 days: avg %s."
          % (r(c["up_1d_pct"]), f(c["avg_1d"]), r(c["up_5d_pct"]), f(c["avg_5d"]), f(c["avg_20d"])))
    print("  Within 5 days: best %s, worst %s on average. Their target first %d time(s), their stop first %d."
          % (f(c["avg_best_5d"]), f(c["avg_worst_5d"]), c["target_first"], c["stop_first"]))
    if c["closed"]:
        print("  Calls they posted an exit for: %d, average result %s from the price when they posted the buy." % (c["closed"], f(c["avg_realized"])))
    print("  Past calls are not a forecast, and these are moves from THEIR price: you'd usually get in later.")


# ---------------------------------------------------------------- Robinhood (you place it; the tracker records it)

RH_REPLY = "yes, I placed it myself on Robinhood"


def ready_ticket(now_pinned: Optional[str]) -> Optional[dict]:
    """Order 1 if trader-risk passed it today, else None (with the reason printed)."""
    orders = (read_json(TRADER / "orders.json") or {}).get("orders", [])
    risk = read_json(TRADER / "state" / "risk.json") or {}
    today = clock.now_ny(now_pinned).date().isoformat()
    if not orders:
        print("No proposed order. Run track.py plan SYMBOL first.")
        return None
    verdict = next((r for r in risk.get("results", []) if r.get("index") == 1), {})
    if risk.get("date") != today or verdict.get("verdict") != "PASS":
        print("Order 1 has no risk PASS today (%s). Don't place it: fix it with track.py plan, or skip the trade."
              % ("; ".join(verdict.get("reasons", [])) or "not checked today"))
        return None
    return {**orders[0], "risk": verdict}


def cmd_rh_ticket(a: argparse.Namespace) -> int:
    o = ready_ticket(a.now)
    if not o:
        return 1
    cfg = load_config()
    sym, qty = o["symbol"], o["qty"]
    stop, target = float(o["stop_loss_stop_price"]), float(o["take_profit_limit_price"])
    entry = (o.get("plan") or {}).get("entry")
    print("ROBINHOOD TICKET: %s. You place it; this tool can't see or touch your Robinhood account." % sym)
    print("Passed your rules: max loss $%.2f at the stop, reward:risk %s.\n" % (o["risk"].get("max_loss") or 0, o["risk"].get("reward_risk")))
    print("1. BUY   Robinhood > %s > Trade > Buy. Order type: Limit order, limit price $%.2f (not Market: a limit"
          " stops you paying more than the plan). Shares: %s. Good for day. Review > Submit." % (sym, entry or 0, qty))
    print("        If it doesn't fill within a few minutes, cancel it. Chasing it higher is the habit you're breaking.")
    print("2. STOP  As soon as it fills: Trade > Sell > Order type: Stop loss order. Stop price $%.2f. Shares: %s."
          " Good for day." % (stop, qty))
    print("3. TAKE PROFIT at $%.2f. Robinhood ties your shares to the stop order, so a second sell order for the same"
          " shares usually isn't allowed. The tracker alerts you at $%.2f (auto-watch in the app):" % (target, target))
    print("        when it rings, cancel the stop order, then sell %s shares (limit at $%.2f, or market)." % (qty, target))
    print("4. FLAT BY %s  Anything still open: cancel the stop order, then sell. No overnight holds." % cfg.get("flat_by", "15:55"))
    print("5. RECORD it here so your limits count it:")
    print("        python3 track.py robinhood bought --price <your fill price>     (in the app: 'I bought it')")
    print("        python3 track.py robinhood sold --price <sell price>            (in the app: 'I sold it')")
    return 0


def cmd_rh_bought(a: argparse.Namespace) -> int:
    o = ready_ticket(a.now)
    if not o:
        print("Nothing recorded. To log a trade that skipped the rules, use track.py journal add.")
        return 1
    qty = a.qty or o["qty"]
    now = now_args(a.now)
    code, out = run("broker", ["approve", "--index", "1", "--reply", RH_REPLY] + now, echo=False)
    if code != 0 or "Recorded your yes" not in out:
        print("Could not record it: %s" % out.strip().splitlines()[0] if out.strip() else "trader-broker refused")
        return 1
    code, out = run("broker", ["result", "--index", "1", "--status", "placed", "--filled-qty", qty,
                               "--filled-price", a.price, "--note", "placed by you on Robinhood"] + now, echo=False)
    if code != 0:
        print(out.strip())
        return code
    print("Recorded: bought %s %s at $%.2f on Robinhood. It now counts toward today's trades and daily loss limit."
          % (qty, o["symbol"], a.price))
    print("Now place the stop-loss order on Robinhood at $%s if you haven't." % o["stop_loss_stop_price"])
    return 0


def cmd_rh_sold(a: argparse.Namespace) -> int:
    plan = read_json(TRADER / "plan.json") or {}
    sym = (a.symbol or plan.get("symbol") or "").upper()
    if not sym:
        print("Which stock? --symbol TSLA")
        return 2
    pf = read_json(TRADER / "portfolio.json") or {}
    held = sum(float(p.get("shares") or 0) for p in pf.get("positions", []) if str(p.get("symbol") or p.get("ticker")).upper() == sym)
    qty = a.qty or held
    if not qty:
        print("The tracker has no %s shares recorded. Record the buy first (robinhood bought)." % sym)
        return 1
    code, out = run("broker", ["fill", "--symbol", sym, "--side", "sell", "--qty", qty, "--price", a.price] + now_args(a.now), echo=False)
    print(out.strip() if code else "Recorded: sold %s %s at $%.2f. Run journal sync after the close for your timing report." % (qty, sym, a.price))
    return code


# ---------------------------------------------------------------- journal

def load_journal() -> list[dict]:
    return (read_json(JOURNAL) or {}).get("trades", [])


def save_journal(trades: list[dict]) -> None:
    write_json(JOURNAL, {"trades": sorted(trades, key=lambda t: (t["date"], t.get("entry_time") or ""))})


def cmd_journal_sync(a: argparse.Namespace) -> int:
    fresh = journal.trades_from_broker(read_json(TRADER / "state" / "broker.json") or {}, read_jsonl(PLANS))
    rows, added = journal.merge_trades(load_journal(), fresh)
    save_journal(rows)
    print("Journal: %d trade(s) added from trader-broker's fills, %d total." % (added, len(rows)))
    return 0


def cmd_journal_add(a: argparse.Namespace) -> int:
    try:
        t = journal.manual_trade(a.symbol, a.date or clock.now_ny().date().isoformat(), a.entry_time, a.entry,
                                 a.exit, a.qty, a.stop, a.trigger, a.exit_time, note=a.note or "",
                                 setup=a.setup, option=a.option or bool(a.side), side=a.side,
                                 why=a.why or "", grade=a.grade)
    except ValueError as e:
        print("Not added: %s" % e)
        return 2
    rows = journal.add_manual(load_journal(), t)
    t = rows[-1]
    save_journal(rows)
    e = journal.enrich(t, load_config().get("no_entries_before"))
    print("Added %s: %s after the open (%s), R %s, P&L %s." % (t["symbol"], e["minutes_after_open"], e["bucket"],
                                                              e["R"], e["pnl"]))
    return 0


def cmd_journal_grade(a: argparse.Namespace) -> int:
    trades = load_journal()
    if not any(t["id"] == a.id for t in trades):
        print("No journal trade with id %s. python3 track.py journal list shows them." % a.id)
        return 2
    save_journal([{**t, "grade": a.grade.upper()} if t["id"] == a.id else t for t in trades])
    print("Graded %s: %s." % (a.id, a.grade.upper()))
    return 0


def cmd_journal_list(a: argparse.Namespace) -> int:
    for t in load_journal()[-20:]:
        e = journal.enrich(t, load_config().get("no_entries_before"))
        print("%-38s %s %-5s P&L %8s  grade %s  %s" % (t["id"], t["date"], t["symbol"], e["pnl"], t.get("grade") or "-",
                                                     t.get("why") or t.get("note") or ""))
    return 0


def skip_bars(symbol: str, date: str) -> list[dict]:
    from tracker import bars
    return bars.intraday(symbol, date)


def insights_report() -> dict:
    from tracker import insights, review
    trades = load_journal()
    return {**insights.breakdown(trades), "skips": insights.skips_report(skip_bars), "daily": review.daily_pnl(trades)}


def review_report(now: dt.datetime) -> dict:
    from tracker import insights, review
    return review.week_review(load_journal(), insights.skips_report(skip_bars), habit_cfg(), now.date())


def cmd_review(a: argparse.Namespace) -> int:
    r = review_report(clock.now_ny(a.now))
    if a.json:
        print(json.dumps(r))
        return 0
    s = r["summary"]
    print("Week %s to %s: %d trades, win %s%%, P&L $%.2f" % (r["from"], r["to"], s["count"], s["win_rate"], s["pnl"]))
    for title, key in (("Best", "best"), ("Worst", "worst")):
        for t in r[key]:
            print("  %s: %s %s %s $%.2f %s" % (title, t["date"], t["symbol"], t["side"] or "", t["pnl"], t["why"]))
    for b in r["rules_broken"]:
        print("  Rule broken: %s (%s)" % (b["rule"], b["trade"]))
    for k in r["costly_skips"]:
        print("  Costly skip: %s %s %s (best %s%%)" % (k["date"], k["symbol"], k["side"], k["outcome"]["best_pct"]))
    print("Repeat: " + r["repeat"])
    return 0


DEFAULT_SETUP_SYMBOLS = ("SPY", "QQQ")


def setups_report(now: dt.datetime, symbols: str = "", leverage: float = 0) -> dict:
    from tracker import bars, monitor, setuptest
    today = now.date().isoformat()
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()] if symbols else monitor.load(today)
    syms = [s for s in syms if bars.valid(s)][:12] or list(DEFAULT_SETUP_SYMBOLS)
    cfg = habit_cfg()
    lev = float(leverage or cfg.get("setup_test_leverage") or setuptest.DEFAULT_LEVERAGE)
    order = float(cfg.get("max_option_order_usd") or cfg.get("max_order_usd") or 1000)
    # any past date gives the cached 60 days of 5-minute bars
    past = (now.date() - dt.timedelta(days=1)).isoformat()
    return setuptest.run(syms, lambda s: bars.intraday(s, past), lev, order, skip_date=today)


def cmd_engines(a: argparse.Namespace) -> int:
    from tracker import enginescore
    r = enginescore.page()
    if a.json:
        print(json.dumps(r))
        return 0
    if r.get("error"):
        print(r["error"])
        return 1
    print("Which reads help (%s to %s). %s" % (r["first_day"], r["last_day"], r["basis"]))
    for e in r["engines"]:
        m, b = e["main"], (e.get("baseline") or {}).get("main")
        fmt = lambda t: "-" if not t or t["rate"] is None else "%.1f%% (%d/%d, 95%% %d-%d%%)" % (
            t["rate"], t["right"], t["scored"], t["range"][0], t["range"][1])
        print("  %-48s %2d sessions  %s  vs %s %s  -> %s" % (e["label"], e["sessions"], fmt(m),
              e.get("baseline_label") or "no baseline", fmt(b), e["verdict"]))
    return 0


def cmd_setups(a: argparse.Namespace) -> int:
    r = setups_report(clock.now_ny(a.now), a.symbols or "", a.leverage or 0)
    if a.json:
        print(json.dumps(r))
        return 0
    print("Setups tested on %s over %d days (option = stock move x %g, estimate):"
          % (", ".join(r["symbols"]), r["days"], r["leverage"]))
    for s in r["setups"].values():
        if not s["trades"]:
            print("  %s: no trades" % s["name"])
            continue
        print("  %-24s %3d trades  win %3d%%  avg %+6.1f%%  best %+.0f%%  worst %+.0f%%  ~$%+.0f on $%.0f orders"
              % (s["name"], s["trades"], s["win_rate"], s["avg_pct"], s["best_pct"], s["worst_pct"], s["usd"], r["order_usd"]))
    print("Better so far: " + r["setups"][r["better"]]["name"] if r["better"] else "No clear winner yet (within 1% a trade, or too few trades).")
    for e in r["errors"]:
        print("  skipped " + e)
    return 0


def cmd_insights(a: argparse.Namespace) -> int:
    r = insights_report()
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    o = r["overall"]
    print("%d trade(s), win rate %s%%, P&L $%.2f." % (o["count"], o["win_rate"], o["pnl"]))
    for title, key in (("Call vs put", "by_side"), ("Time of day", "by_time"), ("Trade number", "by_number")):
        print(title + ":")
        for s in r[key]:
            print("  %-24s %3d trades  win %5s%%  avg $%7s  total $%.2f" % (s["slice"], s["count"], s["win_rate"], s["avg"], s["pnl"]))
    print("Worst losing streak: %d in a row (now %d). Deepest drawdown: $%.2f."
          % (r["max_losses_in_a_row"], r["losses_in_a_row_now"], r["max_drawdown"]))
    for s in r["skips"][:10]:
        out = s["outcome"]
        print("Skipped %s %s %s at $%.2f: %s" % (s["date"], s["symbol"], s["side"], s["price"],
                                                 out["verdict"] if out else "no bars yet"))
    return 0


def cmd_health(a: argparse.Namespace) -> int:
    from tracker import health
    if a.audit:
        health.package_audit(force=True)
    r = health.report({}, False)
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    s = r["security"]
    print("Yahoo: %s" % ("cooling down %d s (%s)" % (r["yahoo"]["seconds_left"], r["yahoo"]["reason"]) if r["yahoo"]["cooling"] else "ok"))
    print("Disk encryption (FileVault): %s" % {True: "on", False: "OFF: turn it on in System Settings > Privacy & Security", None: "unknown"}[s["filevault"]])
    print("Private folders: %s" % ("only you can read them" if s["private_folders_ok"] else "open to others: run  python3 track.py lockdown"))
    print("LSE key: %s" % ("in the Keychain" if s["lse_key_in_keychain"] else "in a file: run  python3 track.py keychain import" if s["lse_key_file"] else "not set"))
    print("Last backup: %s" % (s["last_backup"] or "none yet"))
    pa = s["package_audit"]
    print("Package check: %s" % ("never run: python3 track.py health --audit" if not pa["date"] else
                                 "%s on %s" % ("no known problems" if pa["ok"] else "PROBLEMS FOUND", pa["date"])))
    return 0


def cmd_selftest(a: argparse.Namespace) -> int:
    from tracker import health
    problems = health.self_test(health.default_checks())
    print("\n".join(problems) if problems else "All good: candles, option prices and settings work.")
    return 1 if problems else 0


def cmd_keychain(a: argparse.Namespace) -> int:
    from tracker import lse, secure
    if a.kcmd == "status":
        print("LSE key in Keychain: %s; key file: %s" % (bool(secure.keychain_get("lse_key")), lse.KEY_FILE.exists()))
        return 0
    if not lse.KEY_FILE.exists():
        print("No key file to import (%s)." % lse.KEY_FILE)
        return 1
    where = lse.save_key(lse.KEY_FILE.read_text())
    print("Saved to %s." % where)
    return 0


def cmd_backup(a: argparse.Namespace) -> int:
    from tracker import secure
    out = secure.backup()
    print("Backup: %s" % (out or "today's backup already exists in %s" % secure.BACKUP_DIR))
    return 0


def cmd_lockdown(a: argparse.Namespace) -> int:
    from tracker import secure
    changed = secure.lock_down()
    print("Made %d file(s)/folder(s) private." % len(changed) if changed else "Already private.")
    return 0


def cmd_journal_stats(a: argparse.Namespace) -> int:
    cfg = load_config()
    s = journal.stats(load_journal(), cfg)
    o = s["overall"]
    if not o["count"]:
        print(journal.coaching(s, cfg)[0])
        return 0
    print("%d trade(s) over %d day(s). Win rate %s%%, average %sR, P&L $%.2f."
          % (o["count"], s["days"], o["win_rate"], o["avg_R"], o["pnl"]))
    for b in s["by_bucket"]:
        print("  %-24s %3d trades  win %5s%%  avg %6sR  $%.2f" % (b["bucket"], b["count"], b["win_rate"], b["avg_R"], b["pnl"]))
    for line in journal.coaching(s, cfg):
        print("- " + line)
    return 0



# ---------------------------------------------------------------- habits

SITOUT = TRADER / "sitout.json"
LOCK = TRADER / "state" / "lock.json"
GEX_DAYS = 21  # expirations inside three weeks carry most of the gamma


def habit_cfg() -> dict:
    return {**load_config(), **load_tracker_cfg()}


def all_trades() -> tuple[list[dict], int]:
    """Journal trades plus fills not synced into it yet (enriched), and how many were unsynced."""
    cfg = load_config()
    fresh = journal.trades_from_broker(read_json(TRADER / "state" / "broker.json") or {}, read_jsonl(PLANS))
    merged, unsynced = journal.merge_trades(load_journal(), fresh)
    return [journal.enrich(t, cfg.get("no_entries_before")) for t in merged], unsynced


def today_lock(today: str, now: Optional[dt.datetime] = None) -> dict:
    """The day's lock. The cool-down after a loss needs the time: `now` (default the real clock when it is today)."""
    from tracker import habits
    trades, _ = all_trades()
    now = now or clock.now_ny()
    now_min = now.hour * 60 + now.minute if now.date().isoformat() == today else None
    return habits.lockout([t for t in trades if t.get("date") == today], habit_cfg(), read_json(SITOUT), today, now_min)


def write_day_lock(now: dt.datetime) -> dict:
    """Today's lock to trader/state/lock.json, which trader-risk reads: a locked day blocks every new entry."""
    from tracker import habits
    today = now.date().isoformat()
    lock = today_lock(today, now)
    write_json(LOCK, habits.lock_record(lock, today))
    return lock


def gex_levels(symbol: str, now: dt.datetime) -> dict:
    from tracker import gex, monitor, optchain
    sym = monitor.norm(symbol)
    try:
        first = optchain.chain(sym)
        s = float((first.get("quote") or {}).get("regularMarketPrice") or 0)
        if not s:
            return {"symbol": sym, "error": "No price for %s." % sym}
        limit = now.timestamp() + GEX_DAYS * 86400
        more = [e for e in first["expirations"] if e != first["expiry"] and e <= limit][:3]
        chains = [first] + [optchain.chain(sym, e) for e in more]
    except optchain.ChainError as e:
        return {"symbol": sym, "error": str(e)}
    return {"symbol": sym, "expirations": len(chains), **gex.levels(chains, s, now.date())}


def with_habits(card: dict, cfg: dict, lock: dict, setup: Optional[str], risk: Optional[float],
                option: bool, has_stop: bool) -> dict:
    """The card plus its pre-trade checklist; a bad-day lockout turns GO into DON'T PLACE."""
    from tracker import habits
    out = {**card, "checklist": habits.checklist(cfg, lock, setup, risk, option, has_stop)}
    if lock.get("locked") and out.get("verdict") == "GO":
        out = {**out, "verdict": "DON'T PLACE", "reasons": [lock["why"]] + list(out.get("reasons") or [])}
    return out


def today_strip(now: dt.datetime) -> dict:
    """The Today strip: your limits, how today is going against them, the lock, and market events."""
    from tracker import events, insights
    cfg, today = habit_cfg(), now.date().isoformat()
    trades, _ = all_trades()
    mine = [t for t in trades if t.get("date") == today]
    closed = [t["pnl"] for t in mine if t.get("pnl") is not None]
    lock = today_lock(today, now)
    state, line = clock.window_state(now, cfg)
    return {"now": now.strftime("%Y-%m-%d %H:%M"), "window": state, "window_line": line,
            "trades": len(mine), "max_trades": cfg.get("max_trades_per_day"),
            "pnl": round(sum(closed), 2), "loss": lock.get("loss_usd", 0), "max_loss": cfg.get("max_daily_loss_usd"),
            "max_option_order": cfg.get("max_option_order_usd"), "max_option_loss": cfg.get("max_loss_per_option_trade_usd"),
            "entries": [cfg.get("no_entries_before"), events.flat_by(today, cfg.get("no_entries_after") or "15:30")],
            "flat_by": events.flat_by(today, cfg.get("flat_by") or "15:55"),
            "lock": lock, "losses_in_a_row": insights.streaks(trades)["losses_in_a_row_now"],
            "events_today": events.on_day(today), "upcoming": events.upcoming(today, skip_low=True)[:6],
            "next_24h": events.next_hours(now, 24)[:4],
            # your own journal and the built-in calendar: no market numbers on this strip
            "coverage": {"journal": {"state": "observed"}, "calendar": {"state": "observed"}}}


def cmd_today(a: argparse.Namespace) -> int:
    t = today_strip(clock.now_ny(a.now))
    if a.json:
        print(json.dumps(t))
        return 0
    print("%s  %s" % (t["now"], t["window_line"]))
    print("Trades %d of %s · P&L $%.2f · loss $%.2f of $%s cap%s" % (
        t["trades"], t["max_trades"], t["pnl"], t["loss"], t["max_loss"], " · LOCKED: " + t["lock"]["why"] if t["lock"].get("locked") else ""))
    for e in t["upcoming"]:
        print("  %s %s  %s" % (e["date"], "today" if not e["in_days"] else "in %dd" % e["in_days"], e["label"]))
    return 0


def cmd_habits(a: argparse.Namespace) -> int:
    import json
    from tracker import habits
    trades, unsynced = all_trades()
    sc = habits.scorecard(trades, habit_cfg(), unsynced)
    now = clock.now_ny(a.now)
    sc["lock"] = today_lock(now.date().isoformat(), now)
    from tracker import insights
    ins = insights.breakdown(trades)
    sc["streaks"] = {k: ins[k] for k in ("max_losses_in_a_row", "losses_in_a_row_now", "max_drawdown", "drawdown_low_on")}
    if a.json:
        print(json.dumps(sc))
        return 0
    mark = {"good": "OK  ", "warn": "FIX ", "none": "--  "}
    print("Habits: %d of 8 look good." % sc["good"])
    for r in sc["rows"]:
        print("%s%-28s %s" % (mark[r["status"]], r["title"], r["line"]))
    s = sc["streaks"]
    if ins["overall"]["closed"]:
        print("\nWorst losing streak: %d in a row (now %d) · deepest drawdown: $%.0f%s" % (
            s["max_losses_in_a_row"], s["losses_in_a_row_now"], s["max_drawdown"],
            " on " + s["drawdown_low_on"] if s["drawdown_low_on"] else ""))
    if sc["lock"]["locked"]:
        print("\nLOCKED today: " + sc["lock"]["why"])
    return 0


def cmd_sitout(a: argparse.Namespace) -> int:
    today = clock.now_ny(a.now).date().isoformat()
    if a.state == "off":
        write_json(SITOUT, {})
        print("Sit-out cleared. Losses still lock the day by themselves.")
        return 0
    write_json(SITOUT, {"date": today, "reason": (a.reason or "").strip()[:200]})
    print("Sitting out %s: new trade cards say DON'T PLACE until tomorrow." % today)
    return 0


def cmd_gex(a: argparse.Namespace) -> int:
    import json
    g = gex_levels(a.symbol, clock.now_ny())
    if a.json:
        print(json.dumps(g))
        return 0
    if g.get("error"):
        print(g["error"])
        return 1
    print("%s $%.2f  dealer gamma %s ($%s per 1%% move, %d expirations)" % (
        g["symbol"], g["price"], g["regime"], format(g["total_usd"], ","), g["expirations"]))
    print("  call wall %s · put wall %s · flip %s" % (g["call_wall"], g["put_wall"], g["flip"]))
    for line in g["read"]:
        print("  - " + line)
    print("  Estimate from open interest (updates daily); dealer side assumed. Info only.")
    return 0


# ---------------------------------------------------------------- dashboard / passthrough

def cmd_dashboard(a: argparse.Namespace) -> int:
    from tracker import dashboard
    path = dashboard.build(clock.now_ny(getattr(a, "now", None)))
    print("Dashboard: %s" % path)
    if not getattr(a, "no_open", False) and sys.platform == "darwin":
        subprocess.run(["open", str(path)], check=False)
    return 0


def cmd_state(a: argparse.Namespace) -> int:
    """Everything the app's step guide needs, as JSON."""
    import json
    cfg, tcfg = load_config(), load_tracker_cfg()
    now = clock.now_ny(a.now)
    today = now.date().isoformat()
    state, sentence = clock.window_state(now, cfg)
    _, out = run("alerts", ["clock"] + now_args(a.now), echo=False, timeout=30)
    plan = read_json(TRADER / "plan.json") or {}
    risk = read_json(TRADER / "state" / "risk.json") or {}
    results = risk.get("results", []) if risk.get("date") == today else []
    foc = read_json(FOCUS) or {}
    print(json.dumps({
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "today": today,
        "window": {"state": state, "sentence": sentence},
        "market_line": clock.market_line(out),
        "rules": {k: cfg.get(k) for k in ("no_entries_before", "no_entries_after", "flat_by", "max_trades_per_day",
                                           "max_daily_loss_usd", "max_loss_per_trade_usd", "budget", "paper")},
        "options": {"max_order": cfg.get("max_option_order_usd") or cfg.get("max_order_usd"),
                    "stop_pct": tcfg.get("options_stop_loss_pct"), "take_profit_pct": tcfg.get("options_take_profit_pct"),
                    "block_earnings": tcfg.get("options_block_earnings", True)},
        "or_minutes": tcfg["or_minutes"],
        "usage": today_usage(today),
        "focus": [h["symbol"] for h in foc.get("hits", [])],
        "focus_date": foc.get("date"),
        "plan": {k: plan.get(k) for k in ("symbol", "date", "entry", "stop", "target", "entry_time")} if plan.get("date") == today else None,
        "ticket": [{"symbol": r.get("symbol"), "verdict": r.get("verdict"), "reasons": r.get("reasons")} for r in results],
        "ideas_today": sum(1 for i in load_ideas() if i.get("date") == today),
        "journal_trades": len(load_journal()),
        "accounts": [x["handle"] for x in load_accounts()],
    }))
    return 0


def cmd_panels(a: argparse.Namespace) -> int:
    from tracker import dashboard
    print(dashboard.panels_html(clock.now_ny(a.now)))
    return 0


def cmd_signals(a: argparse.Namespace) -> int:
    import json
    from tracker import monitor
    try:
        only = [monitor.norm(x) for x in a.symbols] or None
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps(monitor.board(clock.now_ny(a.now), load_config(), load_tracker_cfg(), only)))
    return 0


def options_card(symbol: str, kind: str, style: str, now_pinned: Optional[str], days_out: int = 0) -> dict:
    from tracker import monitor, optchain, options
    if now_pinned:
        return {"verdict": "NO DATA", "reasons": ["Option chains are live only: practice replays can't show past option prices."]}
    cfg, tcfg, now = load_config(), load_tracker_cfg(), clock.now_ny()
    sym = monitor.norm(symbol)
    try:
        first = optchain.chain(sym)
        exp = options.pick_expiry(first["expirations"], now.date(), style, days_out)
        ch = first if not exp or exp == first["expiry"] else optchain.chain(sym, exp)
    except optchain.ChainError as e:
        return {"symbol": sym, "verdict": "NO DATA", "reasons": [str(e)]}
    rows = {r.get("symbol"): r for r in monitor.board(now, cfg, tcfg, list(dict.fromkeys([sym, "SPY", "QQQ"])))["signals"]}
    sig = rows.get(sym) or {}
    plan = read_json(TRADER / "plan.json") or {}
    plan = plan if plan.get("date") == now.date().isoformat() else None
    exits = {k: tcfg.get(k) for k in ("options_take_profit_pct", "options_stop_loss_pct", "options_block_earnings")
             if k in tcfg}
    hcfg = {**cfg, **{k: tcfg[k] for k in ("options_scale_out", "options_trail_pct", "options_scale_step_pct",
                                           "options_scale_step_share", "my_setups", "lockout_after_losses") if k in tcfg}}
    c = options.card(sym, kind, style, ch, sig, plan, {**hcfg, **exits}, now, clock.window_state(now, cfg)[0] == "open")
    return with_context(options_extras(c, hcfg, now), first, sig, rows.get("SPY"), rows.get("QQQ"), now)


def with_context(c: dict, first: dict, sig: dict, spy: Optional[dict], qqq: Optional[dict], now: dt.datetime) -> dict:
    """ROOM TIGHT / STRETCHED / COUNTER-TREND / EXP TODAY tags and the index lean on an options card. Info only."""
    from tracker import indicators, options, tradectx
    if not c.get("contracts"):
        return c
    spot = c.get("price")
    move1d = tradectx.one_day_move(indicators.expected_move(first, spot),
                                   options.expiry_date(first["expiry"]) if first.get("expiry") else None, now.date())
    lean = tradectx.index_lean(spy, qqq)
    tags = tradectx.badges(c["kind"], spot, sig.get("prev_close"), c.get("dealers") or {}, move1d, lean,
                           c.get("expiry"), now.date())
    try:
        from tracker import enginescore
        enginescore.record_badges(c.get("symbol") or "", c["kind"], spot, sig.get("prev_close"), c.get("dealers") or {},
                                  tags, now)
    except (OSError, ValueError) as e:
        logging.getLogger(__name__).warning("engines: couldn't record %s tags: %s", c.get("symbol"), e)
    return {**c, "badges": tags, "index_lean": lean, "move_1d": move1d}


def options_extras(c: dict, cfg: dict, now: dt.datetime) -> dict:
    """Dealer levels and the pre-trade checklist on an options card."""
    from tracker import gex
    if not c.get("contracts"):
        return c
    g = gex_levels(c["symbol"], now)
    pick = c["contracts"][c["pick"]]
    risk = round(pick["loss_each"] * max(1, pick["qty"]), 2) if pick.get("loss_each") is not None else None
    setup = ("orb" if c["kind"] == "call" else "orb-down") if c["levels"].get("setup") else None
    out = with_habits(c, cfg, today_lock(now.date().isoformat(), now), setup, risk, True, pick.get("stop_px") is not None
                      or c["levels"].get("stop") is not None)
    wall = gex.wall_in_the_way(g, c["kind"], c["levels"].get("target"))
    return {**out, "dealers": g, "warnings": list(out.get("warnings") or []) + ([wall] if wall else [])}


def print_options(c: dict) -> None:
    print("%s  %s %s %s" % (c["verdict"], c.get("symbol", ""), c.get("style", ""), (c.get("kind") or "") + "s"))
    for r in c.get("reasons", []):
        print("  Why not: " + r)
    for w in c.get("warnings", []):
        print("  Warning: " + w)
    if not c.get("contracts"):
        return
    lv = c["levels"]
    print("Stock $%.2f. Expires %s (%d days). Levels: %s." % (c["price"], c["expiry"], c["dte"], lv["why"]))
    ex = c.get("exits")
    if ex:
        print("  exits on the option: stop -%g%%, take profit +%g%% off your limit; max %s a trade"
              % (ex["stop_pct"], ex["take_profit_pct"], "$%.0f" % c["max_order"]))
    elif lv.get("stop") is not None:
        print("  stock stop $%.2f, stock target $%.2f" % (lv["stop"], lv["target"]))
    print("  %-8s %7s %7s %6s %5s %8s %9s %9s %4s" % ("strike", "limit", "cost", "delta", "IV", "theta/d", "at stop", "at target", "qty"))
    for i, o in enumerate(c["contracts"]):
        f = lambda v: "-" if v is None else "$%.0f" % v  # noqa: E731
        print("%s %-8s %7s %7s %6.2f %4d%% %8s %9s %9s %4d%s" % ("*" if i == c["pick"] else " ", o["strike"], "$%.2f" % o["limit"],
              f(o["premium"]), o["delta"], o["iv"], "$%.2f" % o["theta_day"], f(o["at_stop"]), f(o["at_target"]), o["qty"],
              ("  ! " + "; ".join(o["issues"])) if o["issues"] else ""))


def cmd_options(a: argparse.Namespace) -> int:
    import json
    try:
        c = options_card(a.symbol, a.kind, a.style, a.now, a.days_out)
    except ValueError as e:
        c = {"verdict": "NO DATA", "reasons": [str(e)]}
    if a.json:
        print(json.dumps(c))
    else:
        print_options(c)
    return 0


def cmd_option_order(a: argparse.Namespace) -> int:
    """A paper option order: the contract from the options card, through trader-risk, as a trader-broker ticket."""
    from tracker import options
    cfg = load_config()
    c = options_card(a.symbol, a.kind, a.style, a.now, a.days_out)
    try:
        o = options.order(c, a.contract, a.qty)
    except ValueError as e:
        print("No order: %s" % e)
        return 1
    write_json(TRADER / "orders.json", {
        "created_by": "trader-tracker options", "created_at": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "proposed", "paper": bool(cfg.get("paper", True)), "source": "track.py option-order %s" % c["symbol"],
        "note": "Proposals only. Nothing is placed until trader-risk passes it and you say yes in the chat.",
        "orders": [o]})
    for w in c.get("warnings", []):
        print("Warning: " + w)
    header("Risk check (trader-risk)")
    write_day_lock(clock.now_ny(a.now))
    code, _ = run("risk", now_args(a.now))
    if code != 0:
        print("BLOCKED. Nothing goes to the broker.")
        return code
    plan = o["plan"]
    if plan.get("stock_stop") is not None:
        header("Alerts on %s (trader-alerts)" % plan["underlying"])
        below, above = (plan["stock_stop"], plan["stock_target"]) if a.kind == "call" else (plan["stock_target"], plan["stock_stop"])
        for flag, level, what in (("--below", below, "stop" if a.kind == "call" else "target"),
                                  ("--above", above, "target" if a.kind == "call" else "stop")):
            run("alerts", ["add", "--symbol", plan["underlying"], flag, "%.2f" % level,
                           "--note", "%s hit: sell the %s %s" % (what, plan["underlying"], a.kind)])
    header("Ticket (trader-broker)")
    run("broker", ["show"] + now_args(a.now))
    print("\nTo place it on your paper account (paper per your config; Claude checks the Alpaca account first):"
          " in Claude, say \"place order 1\". You reply yes, then click Allow once. This tool never places orders.")
    return 0


# ---------------------------------------------------------------- his daily levels (callouts)

def last_price(symbol: str) -> Optional[float]:
    """Latest 5-min close, falling back to the delayed quote. None when neither answers."""
    from tracker import bars
    try:
        rows = bars.daily(symbol)
        if rows:
            return float(rows[-1]["close"])
    except bars.BarsError:
        pass
    q = quote(symbol)
    return q["price"] if q else None


def cmd_callouts(a: argparse.Namespace) -> int:
    import json
    from concurrent.futures import ThreadPoolExecutor
    from tracker import callouts, monitor
    now = clock.now_ny(a.now)
    today = now.date().isoformat()
    doc = read_json(CALLOUTS) or {}
    if a.ccmd == "paste":
        text = (sys.stdin.read() if a.text == "-" else a.text or "")
        try:
            handle = accounts.norm_handle(a.handle or load_tracker_cfg().get("callouts_handle") or callouts.DEFAULT_HANDLE)
            parsed = callouts.parse(text, monitor.universe())
        except ValueError as e:
            print(json.dumps({"error": str(e)}) if a.json else "Not saved: %s" % e)
            return 2
        syms = [c["symbol"] for c in parsed["calls"]]
        with ThreadPoolExecutor(max_workers=4) as pool:
            prices = dict(zip(syms, pool.map(last_price, syms)))
        calls = [callouts.finish(c, prices.get(c["symbol"])) for c in parsed["calls"]]
        notes = [{k: n[k] for k in ("text", "mentions")} for n in parsed["notes"]]
        if not a.dry_run:
            write_json(CALLOUTS, callouts.with_day(doc, today, handle, calls, notes, a.replace))
            ensure_account(handle)
        if a.json:
            print(json.dumps({"date": today, "handle": handle, "calls": calls, "notes": notes, "saved": not a.dry_run}))
            return 0
        print("%s's levels for %s%s:" % (handle, today, " (preview, not saved)" if a.dry_run else ""))
        for c in calls:
            dropped = "  (ignored %s: too far from $%.2f)" % (", ".join(callouts._f(d) for d in c["dropped"]), c["price_at_paste"]) if c["dropped"] else ""
            print("  %-5s %s%s" % (c["symbol"], callouts.summary(c), dropped))
        for n in notes:
            print("  note%s: %s" % (" (%s)" % ", ".join(n["mentions"]) if n["mentions"] else "", n["text"]))
        print("They show on the signal board today with their levels drawn on the chart. These levels are their read;"
              " your own entry, stop and risk rules still decide a trade.")
        return 0
    day = callouts.today_doc(doc, today)
    if a.json:
        print(json.dumps({"date": today, **day}))
        return 0
    if not day:
        print("No levels saved for %s. Paste them: track.py callouts paste < posts.txt" % today)
        return 0
    calls = day.get("calls", [])
    prices = {}
    if a.ccmd == "check":
        with ThreadPoolExecutor(max_workers=4) as pool:
            prices = dict(zip([c["symbol"] for c in calls], pool.map(last_price, [c["symbol"] for c in calls])))
    print("%s's levels for %s:" % (day.get("handle", callouts.DEFAULT_HANDLE), today))
    for c in calls:
        line = "  %-5s %s" % (c["symbol"], callouts.summary(c))
        if a.ccmd == "check":
            px = prices.get(c["symbol"])
            st = callouts.status(c, px)
            line += "\n        $%s  %s %s" % ("%.2f" % px if px else "?", st["state"], st["text"])
        print(line)
    for n in day.get("notes", []):
        print("  note: %s" % n["text"])
    return 0


def cmd_monitor(a: argparse.Namespace) -> int:
    import json
    from tracker import monitor, watchtext
    today = clock.now_ny(a.now).date()
    try:
        if a.mcmd == "paste":
            text = sys.stdin.read() if a.text == "-" else a.text
            parsed = watchtext.parse(text, monitor.universe())
            res = parsed if a.dry_run else {**parsed, **monitor.add_many(parsed["found"], a.span, today)}
            res = {**res, "until": watchtext.expiry(a.span, today)}
        elif a.mcmd in ("add", "remove") and not a.symbol:
            raise ValueError("which ticker? e.g. monitor %s NVDA" % a.mcmd)
        elif a.mcmd == "add":
            res = monitor.add_many([{"symbol": a.symbol}], a.span, today)
        elif a.mcmd == "remove":
            res = {"items": [], "removed": [monitor.norm(a.symbol)]}
            monitor.remove(a.symbol, today)
        elif a.mcmd == "clear":
            monitor.clear(today)
            res = {"cleared": True}
        else:
            res = {}
    except ValueError as e:
        print(json.dumps({"error": str(e)}) if a.json else "Not changed: %s" % e)
        return 2
    items = monitor.active(today.isoformat())
    if a.json:
        print(json.dumps({**res, "items": items}))
        return 0
    print_watch_result(res, a.dry_run)
    print("Watchlist (%d): %s" % (len(items), ", ".join(
        "%s%s" % (i["symbol"], " until %s" % i["until"] if i.get("until") else "") for i in items) or "empty"))
    return 0


def print_watch_result(res: dict, dry_run: bool) -> None:
    if "found" in res:
        print("%s %s" % ("Would add" if dry_run else "Found", ", ".join(f["symbol"] for f in res["found"]) or "no tickers"))
    if res.get("skipped"):
        print("Skipped (not a known ticker; write $%s to force it): %s" % (res["skipped"][0], ", ".join(res["skipped"])))
    if res.get("extended"):
        print("Already on it, date extended: %s" % ", ".join(res["extended"]))
    if res.get("full"):
        print("No room for: %s (the list holds 25; remove some first)" % ", ".join(res["full"]))


def lock_files() -> list:
    """Every file today_lock reads."""
    return [CONFIG, TRACKER_CFG, JOURNAL, TRADER / "state" / "broker.json", PLANS, SITOUT]


def live_locked():
    """The live watcher's day-lock check: why new trades are locked, or "". Asked many times per price, so the
    answer is kept until the minute turns or one of its files changes."""
    from tracker import lockcheck
    kept = lockcheck.Remembered()

    def locked(today: str) -> str:
        now = clock.now_ny()

        def work() -> str:
            lock = today_lock(today, now)
            return lock["why"] if lock.get("locked") else ""
        return kept.get((today, now.date(), now.hour * 60 + now.minute), lock_files(), work)
    return locked


def live_watcher():
    from tracker import livestream
    return livestream.Watcher(lambda: (load_config(), load_tracker_cfg()), live_locked())


def cmd_remote(a: argparse.Namespace) -> int:
    from tracker import remote
    return remote.main([a.action] + (["--force"] if a.force else []))


def cmd_app(a: argparse.Namespace) -> int:
    from tracker import server
    watcher = live_watcher()
    stop_live = watcher.start()   # live breakout notifications while the app is open
    try:
        return server.serve(a.port, open_browser=not a.no_open, live=watcher)
    finally:
        stop_live.set()


def cmd_premarket(a: argparse.Namespace) -> int:
    """Pre-market gap, high and low for your board stocks (the latest pre-market session)."""
    from tracker import livealert, livestream, monitor, premarket
    now = clock.now_ny()
    today = now.date().isoformat()
    syms = a.symbols or [s for s, _ in monitor.board_symbols(today, monitor.positions(today))]
    if not syms:
        print("No stocks on your board. Add some: python3 track.py monitor add NVDA --for week")
        return 1
    items = []
    for s in syms:
        try:
            items.append((s, premarket.summarize(premarket.fetch_rows(s))))
        except Exception as e:  # noqa: BLE001 - one bad ticker shouldn't hide the rest
            print("%-6s could not read: %s" % (s, e))
    if a.json:
        print(json.dumps({s: p for s, p in items}, indent=2))
        return 0
    days = sorted({p["date"] for _, p in items if p})
    header("Pre-market %s (4:00-9:30 ET; Yahoo has no pre-market volume)" % (days[-1] if days else ""))
    print("%-6s %8s %10s %10s %10s %10s" % ("", "gap", "high", "low", "last", "prev close"))
    for s, p in sorted(items, key=lambda sp: -abs((sp[1] or {}).get("gap_pct") or 0)):
        if not p:
            print("%-6s no pre-market trades" % s)
            continue
        print("%-6s %+7.2f%% %10.2f %10.2f %10.2f %10s" % (s, p["gap_pct"] or 0, p["high"], p["low"], p["last"],
                                                          "%.2f" % p["prev_close"] if p["prev_close"] else "-"))
    if a.notify:
        text = premarket.summary(items)
        if text:
            livestream.notify(livealert.Alert("PRE", "PREMARKET", text[0], text[1], False))
            print("\nSent the summary as a notification.")
    return 0


def cmd_live(a: argparse.Namespace) -> int:
    """Live breakout notifications without the app (the app runs the same thing by itself)."""
    import threading
    from tracker import livealert, livestream
    if a.test:
        livestream.notify(livealert.Alert("TEST", "GO", "BUY signal: TEST closed $100.00",
                                          "This is what a BUY alert looks like (Glass sound). Checklist, then Robinhood.", True))
        threading.Event().wait(4)
        livestream.notify(livealert.Alert("TEST", "SELL", "SELL: TEST hit your stop $95.00",
                                          "This is what a SELL alert looks like (Basso sound). Sell it in Robinhood.", True))
        print("Sent a BUY test (Glass sound) and a SELL test (Basso sound).")
        print("No banner? System Settings > Notifications > Script Editor: allow. No sound? Check your Mac's volume.")
        return 0
    w = live_watcher()
    stop = w.start()
    print("Live alerts on (Yahoo stream). Mac notifications for breakouts on your board. Ctrl+C stops.")
    try:
        last = None
        while True:
            threading.Event().wait(15)
            s = w.status
            line = "%s · %d symbols%s" % (s["state"], len(s["symbols"]), (" · " + s["error"]) if s["error"] else "")
            if line != last:
                print(clock.now_ny().strftime("%H:%M:%S"), line, " ".join(s["symbols"]))
                last = line
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        stop.set()
    return 0


def cmd_earnings(a: argparse.Namespace) -> int:
    return run("analyst", a.tickers + ["--metrics", "trader/metrics.json"])[0]


def cmd_news_page(a: argparse.Namespace) -> int:
    import json
    from tracker import newsfeed
    print(json.dumps(newsfeed.page(clock.now_ny(), refresh=a.refresh)))
    return 0


def cmd_vix(a: argparse.Namespace) -> int:
    """How each ticker's daily moves line up with the VIX (20- and 60-day correlation)."""
    import json
    from tracker import bars, monitor, vix
    try:
        syms = [monitor.norm(x) for x in a.symbols]
    except ValueError as e:
        print(json.dumps({"error": str(e)}) if a.json else "vix: %s" % e)
        return 2
    if not syms:
        today = clock.now_ny().date().isoformat()
        syms = [s for s, _ in monitor.board_symbols(today, monitor.positions(today))]
    rep = vix.report(syms, live_loader=bars.live_daily)
    if a.json:
        print(json.dumps(rep, indent=2))
        return 0 if "error" not in rep else 1
    if "error" in rep:
        print(rep["error"])
        return 1
    lv = rep["vix"]
    print("VIX %.2f (%+.2f%% on the day, %s) %s" % (lv["value"], lv["change_pct"] or 0, lv["mood"],
                                                   "live" if lv.get("live") else "as of %s close" % lv["date"]))
    print("%-7s %7s %7s %8s  %s" % ("ticker", "20d", "60d", "per +10%", "reads as"))
    fmt = lambda v: "–" if v is None else "%+.2f" % v
    for r in rep["symbols"]:
        if "error" in r:
            print("%-7s %s" % (r["symbol"], r["error"]))
            continue
        move = "–" if r["beta"] is None else "%+.1f%%" % (r["beta"] * 10)
        print("%-7s %7s %7s %8s  %s" % (r["symbol"], fmt(r["corr_20d"]), fmt(r["corr_60d"]), move, r["label"]["text"]))
    print("Correlation of daily % changes: -1 = moves opposite the VIX, 0 = unrelated. Past behaviour, not a signal.")
    return 0


def cmd_plays(a: argparse.Namespace) -> int:
    """Plays: list today's and open ones, add one you saw elsewhere, remove one, show hit rates, or price them now."""
    import json
    from tracker import plays, playscan, playspage
    now = clock.now_ny()
    try:
        if a.pcmd == "add":
            p = playscan.add_typed(" ".join(a.text), now)
            print("Added %s at %s (midpoint). id %s" % (plays.label(p), p["entry"], p["id"]))
            return 0
        if a.pcmd == "remove":
            plays.remove(" ".join(a.text))
            print("Removed.")
            return 0
        if a.pcmd == "track":
            print("Priced %d open play(s)." % playscan.track(now))
            return 0
        out = playspage.page(now)
    except (plays.PlayError, RuntimeError) as e:
        print("plays: %s" % e)
        return 2
    if a.json:
        print(json.dumps(out if a.pcmd == "list" else out["stats"], indent=2))
        return 0
    if a.pcmd == "edge":
        e = out["edge"]
        if not e["all"]["n"]:
            print("No tracked plays to measure yet (a play counts after an hour of tracking).")
            return 0
        print("+25%% before the stop, shrunk toward the overall rate; groups under %d plays are 'too few'." % e["min_sample"])
        for f in [{"name": "All", "groups": [{"value": "everything", **e["all"]}]}] + e["features"] + ([{"name": "Tags", "groups": e["tags"]}] if e["tags"] else []):
            print("\n" + f["name"])
            for g in f["groups"]:
                print("  %-26s %4d plays  +25%% %3d%% (%d-%d)  +50%% %3d%%  +100%% %3d%%  stop first %3d%%%s"
                      % (g["value"], g["n"], g["shrunk_25"], g["range_25"][0], g["range_25"][1], g["clean_50"], g["clean_100"],
                         g["stop_first"], "" if not g["thin"] else "  too few"))
        return 0
    if a.pcmd == "stats":
        for name, st in out["stats"].items():
            if st["plays"]:
                print("%-6s %d plays  +25%% %d (%d before the stop)  +50%% %d  +100%% %d  stop crossed first %d"
                      % (name, st["plays"], st["hit_25"], st["clean_25"], st["hit_50"], st["hit_100"], st["stop_first"]))
        return 0
    for title, rows in (("Today", out["today"]), ("Open swings from earlier", out["earlier"])):
        print("%s: %s" % (title, "none" if not rows else len(rows)))
        for r in rows:
            print("  %s %s %-22s entry %-7s peak %+6.0f%%  now %-7s %+5.0f%%%s  %s"
                  % (r["date"][5:], r["time"], r["label"], r["entry"], r["peak_pct"], r["now"], r["now_pct"],
                     "  PRIME" if r["prime"] else "", r["id"]))
    return 0


def cmd_flow(a: argparse.Namespace) -> int:
    """Option premium flow: manage the list, or collect in this terminal without the app."""
    import json
    import threading
    from tracker import flow
    try:
        if a.fcmd == "add":
            flow.add(a.symbol)
        elif a.fcmd == "remove":
            flow.remove(a.symbol)
        elif a.fcmd == "show":
            print(json.dumps(flow.page(a.symbol or None, a.window, a.strikes, None, None, clock.now_ny()), indent=2))
            return 0
        elif a.fcmd == "watch":
            def report(wrote: list) -> None:
                for w in wrote:
                    calls = sum(b - s for k, (b, s) in w["tick"]["d"].items() if k[0] == "C")
                    puts = sum(b - s for k, (b, s) in w["tick"]["d"].items() if k[0] == "P")
                    print("%s %-5s calls net $%+.0f  puts net $%+.0f" % (w["tick"]["t"], w["symbol"], calls, puts))
            print("Collecting option flow once a minute, 9:30 to 4:20 New York (Ctrl+C to stop). "
                  "Don't run this while the app is open: the app already collects.")
            try:
                flow.Collector().run(threading.Event(), on_poll=report)
            except KeyboardInterrupt:
                print("\nStopped.")
            return 0
    except flow.FlowError as e:
        print("flow: %s" % e)
        return 2
    print("Tracking: %s" % (", ".join(i["symbol"] for i in flow.tracked()) or "nothing yet"))
    return 0


def cmd_lse_key(a: argparse.Namespace) -> int:
    import getpass
    from tracker import lse
    key = sys.stdin.readline() if not sys.stdin.isatty() else getpass.getpass("Paste your LSE API key (hidden): ")
    try:
        path = lse.save_key(key)
    except ValueError as e:
        print("Not saved: %s" % e)
        return 1
    print("Saved to %s (only you can read it). Checking it..." % path)
    return cmd_lse_status(a)


def cmd_lse_status(a: argparse.Namespace) -> int:
    from tracker import bars, lse
    if not lse.enabled():
        print("No LSE key. Run: python3 track.py lse key   (prices come from Yahoo until then)")
        return 1
    try:
        u = lse.usage()
    except lse.LSEError as e:
        print("LSE refused the key: %s" % e)
        return 1
    rows = u.get("rows", {})
    print("LSE key OK: plan %s, %s calls/min, %s of %s rows used today"
          % (u.get("plan"), u.get("calls_per_minute"), rows.get("used_today"), rows.get("per_day")))
    sym = a.symbol.upper()
    try:
        got = bars._from_lse(sym, "5d", "5m")
    except lse.LSEError as e:
        print("Bars test failed for %s: %s" % (sym, e))
        return 1
    if not got:
        print("LSE returned no 5-minute bars for %s" % sym)
        return 1
    last = got[-1]
    print("%s: %d regular-session 5-min bars, last %s close %s" % (sym, len(got), last["t"], last["close"]))
    print("The app now reads prices from LSE (Yahoo only if LSE refuses a call).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Trader Tracker over the Day-trade-skill pack. Never places orders.")
    p.add_argument("--now", help='pin New York time, e.g. "2026-10-27 10:36" (replays)')
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    ls = sub.add_parser("lse", help="London Strategic Edge price data").add_subparsers(dest="lcmd", required=True)
    for name, fn in (("key", cmd_lse_key), ("status", cmd_lse_status)):
        lp = ls.add_parser(name)
        lp.add_argument("--symbol", default="SPY")
        lp.set_defaults(fn=fn)
    m = sub.add_parser("morning")
    m.add_argument("--symbols", help="scan only these, comma separated (fast)")
    m.add_argument("--skip-scan", action="store_true", help="reuse the last scan")
    m.add_argument("--no-open", action="store_true")
    m.set_defaults(fn=cmd_morning)
    o = sub.add_parser("orb")
    o.add_argument("--all", action="store_true", help="scan the whole universe, not the focus list")
    o.set_defaults(fn=cmd_orb)
    pl = sub.add_parser("plan")
    pl.add_argument("symbol")
    pl.add_argument("--level", type=float, help="a level setup instead of the opening range")
    pl.add_argument("--session", choices=("open", "midday", "power"),
                    help="default: from the clock (open 9:30-10:30, midday, power from 15:00)")
    pl.add_argument("--stop", help="or-mid | or-low | pct:X | atr:K")
    pl.add_argument("--stop-price", type=float)
    pl.add_argument("--target", help="2R | 1.5R | price:X")
    pl.set_defaults(fn=cmd_plan)
    sub.add_parser("watch").set_defaults(fn=cmd_watch)
    f = sub.add_parser("follow").add_subparsers(dest="fcmd", required=True)
    fa = f.add_parser("add")
    fa.add_argument("handle")
    fa.add_argument("symbol")
    fa.add_argument("note", nargs="?")
    fa.set_defaults(fn=cmd_follow_add)
    f.add_parser("list").set_defaults(fn=cmd_follow_list)
    f.add_parser("check").set_defaults(fn=cmd_follow_check)
    fs = f.add_parser("skip")
    fs.add_argument("id")
    fs.set_defaults(fn=cmd_follow_skip)
    ac = sub.add_parser("account", help="accounts you copy trades from").add_subparsers(dest="acmd", required=True)
    aa = ac.add_parser("add")
    aa.add_argument("handle")
    aa.set_defaults(fn=cmd_account_add)
    ac.add_parser("list").set_defaults(fn=cmd_account_list)
    apst = ac.add_parser("paste", help="log one of their posts; - reads the text from stdin")
    apst.add_argument("handle")
    apst.add_argument("--text", required=True)
    apst.add_argument("--posted", help='when they posted, New York time: "2026-10-27 09:41"')
    apst.set_defaults(fn=cmd_account_paste)
    asc = ac.add_parser("score")
    asc.add_argument("handle", nargs="?")
    asc.set_defaults(fn=cmd_account_score)
    rh = sub.add_parser("robinhood", help="place it yourself on Robinhood; record it here").add_subparsers(dest="rcmd", required=True)
    rh.add_parser("ticket").set_defaults(fn=cmd_rh_ticket)
    rb = rh.add_parser("bought")
    rb.add_argument("--price", type=float, required=True)
    rb.add_argument("--qty", type=float)
    rb.set_defaults(fn=cmd_rh_bought)
    rs = rh.add_parser("sold")
    rs.add_argument("--price", type=float, required=True)
    rs.add_argument("--qty", type=float)
    rs.add_argument("--symbol")
    rs.set_defaults(fn=cmd_rh_sold)
    j = sub.add_parser("journal").add_subparsers(dest="jcmd", required=True)
    j.add_parser("sync").set_defaults(fn=cmd_journal_sync)
    j.add_parser("stats").set_defaults(fn=cmd_journal_stats)
    ja = j.add_parser("add", help="log a trade by hand, e.g. one placed in another app")
    ja.add_argument("symbol")
    ja.add_argument("--date")
    ja.add_argument("--entry-time", required=True, help="9:35 or 10:35 AM, New York time")
    ja.add_argument("--entry", type=float, required=True)
    ja.add_argument("--exit", type=float, required=True)
    ja.add_argument("--exit-time")
    ja.add_argument("--qty", type=float, required=True)
    ja.add_argument("--stop", type=float)
    ja.add_argument("--trigger", type=float, help="the price where the setup triggered, to measure chasing")
    ja.add_argument("--note")
    ja.add_argument("--setup", help="which of your setups this was, e.g. orb")
    ja.add_argument("--option", action="store_true", help="prices are per share of an option: P&L x100")
    ja.add_argument("--side", choices=("call", "put"), help="for an option: was it a call or a put (implies --option)")
    ja.add_argument("--why", help="one line: why you took it")
    ja.add_argument("--grade", choices=("A", "B", "C", "a", "b", "c"), help="how well you followed your plan")
    ja.set_defaults(fn=cmd_journal_add)
    jg = j.add_parser("grade", help="grade a journal trade A, B or C after it's done")
    jg.add_argument("id", help="the trade's id (python3 track.py journal list shows them)")
    jg.add_argument("grade", choices=("A", "B", "C", "a", "b", "c"))
    jg.set_defaults(fn=cmd_journal_grade)
    jl = j.add_parser("list", help="your last 20 journal trades with ids, reasons and grades")
    jl.set_defaults(fn=cmd_journal_list)
    td = sub.add_parser("today", help="the Today strip: limits, trades and loss so far, lock, market events")
    td.add_argument("--json", action="store_true")
    td.set_defaults(fn=cmd_today)
    rv = sub.add_parser("review", help="the Friday review: best and worst trades, rules broken, costly skips")
    rv.add_argument("--json", action="store_true")
    rv.set_defaults(fn=cmd_review)
    su = sub.add_parser("setups", help="test the opening-range breakout against a VWAP reclaim on ~60 days of bars")
    su.add_argument("--json", action="store_true")
    su.add_argument("--symbols", help="comma-separated tickers (default: your watchlist)")
    su.add_argument("--leverage", type=float, help="option %% move per 1%% stock move (default 25)")
    su.set_defaults(fn=cmd_setups)
    en = sub.add_parser("engines", help="which reads help: the lean, gamma regime and tags scored against the market")
    en.add_argument("--json", action="store_true")
    en.set_defaults(fn=cmd_engines)
    ins = sub.add_parser("insights", help="your results by call/put, time of day and trade number; streaks; skips")
    ins.add_argument("--json", action="store_true")
    ins.set_defaults(fn=cmd_insights)
    hl = sub.add_parser("health", help="is everything working: live prices, Yahoo, backups, folder privacy, packages")
    hl.add_argument("--json", action="store_true")
    hl.add_argument("--audit", action="store_true", help="check the outside package for known security problems now")
    hl.set_defaults(fn=cmd_health)
    st = sub.add_parser("selftest", help="the 9:00 check: candles, option prices, settings")
    st.set_defaults(fn=cmd_selftest)
    kc = sub.add_parser("keychain", help="move your LSE key file into the macOS Keychain")
    kc.add_argument("kcmd", choices=("import", "status"))
    kc.set_defaults(fn=cmd_keychain)
    bk = sub.add_parser("backup", help="copy trader/ to ~/Library/Application Support/trader-tracker/backups now")
    bk.set_defaults(fn=cmd_backup)
    lk = sub.add_parser("lockdown", help="make trader/, practice/ and the key folder readable only by you")
    lk.set_defaults(fn=cmd_lockdown)
    hb = sub.add_parser("habits", help="the 8 habits scorecard from your journal")
    hb.add_argument("--json", action="store_true")
    hb.set_defaults(fn=cmd_habits)
    so = sub.add_parser("sitout", help="lock new trades for the rest of today (or 'off')")
    so.add_argument("state", nargs="?", default="on", choices=("on", "off"))
    so.add_argument("--reason")
    so.set_defaults(fn=cmd_sitout)
    gx = sub.add_parser("gex", help="dealer positioning: call wall, put wall, gamma flip (estimate)")
    gx.add_argument("symbol")
    gx.add_argument("--json", action="store_true")
    gx.set_defaults(fn=cmd_gex)
    e = sub.add_parser("earnings")
    e.add_argument("tickers", nargs="+")
    e.set_defaults(fn=cmd_earnings)
    nw = sub.add_parser("news-page", help="the News page's data (JSON): headlines, filings, moves, earnings")
    nw.add_argument("--refresh", action="store_true", help="skip the 5-minute cache")
    nw.set_defaults(fn=cmd_news_page)
    fl = sub.add_parser("flow", help="call and put premium flow by strike for tickers you track")
    fl.add_argument("fcmd", choices=("add", "remove", "list", "show", "watch"))
    fl.add_argument("symbol", nargs="?", default="")
    fl.add_argument("--window", type=int, default=0, help="minutes back (0 = the whole day)")
    fl.add_argument("--strikes", type=int, default=7, help="strikes shown each side of the price")
    fl.set_defaults(fn=cmd_flow)
    pl = sub.add_parser("plays", help="option alerts and how they did: peak, low before peak, +25/50/100%% milestones")
    pl.add_argument("pcmd", nargs="?", default="list", choices=("list", "add", "remove", "stats", "track", "edge"))
    pl.add_argument("text", nargs="*", help="add: INTC 61C 12/4 @0.98   remove: the play id")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(fn=cmd_plays)
    vx = sub.add_parser("vix", help="how each ticker moves with the VIX (fear gauge): 20/60-day correlation")
    vx.add_argument("symbols", nargs="*", help="tickers (default: everything on the signal board)")
    vx.add_argument("--json", action="store_true")
    vx.set_defaults(fn=cmd_vix)
    sub.add_parser("state").set_defaults(fn=cmd_state)
    sub.add_parser("panels").set_defaults(fn=cmd_panels)
    ap = sub.add_parser("app", help="the interactive step-by-step app in your browser")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-open", action="store_true")
    ap.set_defaults(fn=cmd_app)
    rm = sub.add_parser("remote", help="run the app on your home server only when you want it (see tracker/remote.py)")
    rm.add_argument("action", nargs="?", default="status", choices=["start", "stop", "status", "open", "move"])
    rm.add_argument("--force", action="store_true", help="move: overwrite data already on the server")
    rm.set_defaults(fn=cmd_remote)
    pmk = sub.add_parser("premarket", help="pre-market gap, high and low for your board stocks")
    pmk.add_argument("symbols", nargs="*", type=str.upper)
    pmk.add_argument("--notify", action="store_true", help="also send it as a Mac notification")
    pmk.add_argument("--json", action="store_true")
    pmk.set_defaults(fn=cmd_premarket)
    lv = sub.add_parser("live", help="live breakout notifications from Yahoo's price stream")
    lv.add_argument("--test", action="store_true", help="send one test notification and exit")
    lv.set_defaults(fn=cmd_live)
    sg = sub.add_parser("signals", help="buy/sell signals and volume flow (JSON)")
    sg.add_argument("symbols", nargs="*")
    sg.set_defaults(fn=cmd_signals)
    op = sub.add_parser("options", help="calls or puts for a stock setup: contracts, greeks, value at your stop/target")
    op.add_argument("symbol")
    op.add_argument("--kind", choices=("call", "put"), default="call")
    op.add_argument("--style", choices=("weekly", "leaps"), default="weekly")
    op.add_argument("--days-out", type=int, choices=(0, 3, 7), default=0,
                    help="weekly only: the first expiry at least this many days out (0 = the next one)")
    op.add_argument("--json", action="store_true")
    op.set_defaults(fn=cmd_options)
    oo = sub.add_parser("option-order", help="propose a paper option order: risk check, ticket, stock-price alerts")
    oo.add_argument("symbol")
    oo.add_argument("--kind", choices=("call", "put"), default="call")
    oo.add_argument("--style", choices=("weekly", "leaps"), default="weekly")
    oo.add_argument("--days-out", type=int, choices=(0, 3, 7), default=0)
    oo.add_argument("--contract", help="OCC contract symbol from the card (default: the suggested one)")
    oo.add_argument("--qty", type=int, help="contracts (default: as many as your max loss allows)")
    oo.set_defaults(fn=cmd_option_order)
    tk = sub.add_parser("ticket", help="today's plan as one trade card: GO or DON'T PLACE, and the Robinhood numbers")
    tk.add_argument("--json", action="store_true")
    tk.set_defaults(fn=cmd_ticket)
    mo = sub.add_parser("monitor", help="your own watchlist on the signal board")
    mo.add_argument("mcmd", choices=("add", "paste", "remove", "list", "clear"))
    mo.add_argument("symbol", nargs="?", default="")
    mo.add_argument("--text", default="-", help="paste: the list in any format; - reads it from stdin")
    mo.add_argument("--for", dest="span", choices=("day", "week", "keep"), default="day",
                    help="day = today only, week = through Friday, keep = until you remove it")
    mo.add_argument("--dry-run", action="store_true", help="paste: show what it would add")
    mo.add_argument("--json", action="store_true")
    mo.set_defaults(fn=cmd_monitor)
    co = sub.add_parser("callouts", help="daily levels from an account you follow (their shorthand, e.g. 'coin 143 151 under 129')")
    co.add_argument("ccmd", choices=("paste", "list", "check"))
    co.add_argument("--text", default="-", help="paste: his posts; - reads them from stdin")
    co.add_argument("--handle", help="the account (default: callouts_handle in trader/tracker.json)")
    co.add_argument("--replace", action="store_true", help="paste: replace today's levels instead of adding to them")
    co.add_argument("--dry-run", action="store_true", help="paste: show what it reads without saving")
    co.add_argument("--json", action="store_true")
    co.set_defaults(fn=cmd_callouts)
    d = sub.add_parser("dashboard")
    d.add_argument("--no-open", action="store_true")
    d.set_defaults(fn=cmd_dashboard)
    return p


PRIVATE_UMASK = 0o077   # every file the tracker writes is readable only by you


def main(argv: Optional[list[str]] = None) -> int:
    os.umask(PRIVATE_UMASK)
    a = build_parser().parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
