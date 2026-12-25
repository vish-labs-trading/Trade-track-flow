"""What's happening: short plain-word lines about the session, built from facts the app already has. No AI:
fixed templates, filled from facts, each line citing the facts it used.

Facts (each has an id that holds its discrete value, so the id alone says what is true):
    phase       pre-open, open, range set (10:00), lunch (12:00), power hour (3:00), closed (events.close_time, so
                1:00 PM on an early close; a phase that would start after the close is skipped)
    lean1/2     the lean (R1-R6) and lean v2 at their latest change
    flip        SPY above or below the gamma flip
    wall        SPY touched the call or put wall (stays once touched)
    vix         VIX up leanv2.VIX_RISK_OFF_PCT or more today
    macro       a Fed / CPI / jobs window open, then closed
    flow        the biggest 5-minute window of SPY + QQQ net option premium so far (FLOW_BIG_USD or more)
    lead        tech or defensives leading (leanv2's sector check), or even
    drift       SPY's move from the open in DRIFT_STEP_PCT steps (feeds the 5-minute cadence line)

Triggers, checked at fixed steps (9:00, then every 5 minutes from 9:30 to the close):
    phase_change  the phase fact changed
    event         any other fact appeared, changed or went away (the drift alone doesn't count)
    cadence       only the drift changed: a short "where things stand" line, at most one per 5-minute step

fact_hash = sha1 of the sorted fact ids. A line is published only when the hash changes. The day's lines and
every fact a line cites (keyed "id@minute", one per occurrence) are kept in state/story/<day>.json (MAX_LINES lines), so a later recap can only cite
stored facts. Information only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from pathlib import Path
from typing import Callable, Optional

from tracker import bars, clock, events, leanline, leanv2, skills
from tracker.leanv2 import hm12
from tracker.signals import BAR_MIN, OPEN_MIN, bar_min, opening_range
from tracker.skills import read_json, write_json
from tracker.tradectx import lean_from_sides

log = logging.getLogger(__name__)

VERSION = 1
PRE_OPEN_MIN = 9 * 60
STEP_MIN = 5
STEP_LAG_MIN = 2              # a step is read 2 minutes after it, so its 5-minute bar has usually arrived
PHASES = (("open", OPEN_MIN), ("range_set", 10 * 60), ("lunch", 12 * 60), ("power_hour", 15 * 60))
DRIFT_STEP_PCT = 0.5
CADENCE_GAP_MIN = 15          # a cadence line waits this long after the last line of any kind
FLOW_BIG_USD = 500_000
MAX_LINES = 60
MAX_SENTENCES = 3
KEEP_DAYS = 10
WORD = {"calls": "Calls", "puts": "Puts", "neither": "Neither"}


def store_dir() -> Path:
    return skills.TRADER / "state" / "story"


def fact_hash(facts: dict) -> str:
    return hashlib.sha1(json.dumps(sorted(facts)).encode()).hexdigest()


def close_min(day: str, evs: Optional[list] = None) -> int:
    h, m = events.close_time(day, evs).split(":")
    return int(h) * 60 + int(m)


def phase_at(m: int, close: int) -> str:
    if m >= close:
        return "closed"
    name = "pre_open"
    for p, start in PHASES:
        if m >= start:
            name = p
    return name


def steps(close: int) -> list[int]:
    return [PRE_OPEN_MIN] + list(range(OPEN_MIN, close, STEP_MIN)) + [close]


# ---- the day's context ----

def context(day: str, rows: Callable[[str], list[dict]], root: Path, or_minutes: int = 30,
            evs: Optional[list] = None) -> dict:
    """Everything the facts are read from, loaded once: SPY / QQQ bars, leanv2's day data, the lean's changes
    bar by bar (v1 and v2) and SPY's levels."""
    data = leanv2.day_data(day, rows("SPY"), rows("QQQ"), rows, root, or_minutes, evs)
    sa, sb = leanline.sides(data["spy"], or_minutes), leanline.sides(data["qqq"], or_minutes)
    minutes = sorted(set(sa) & set(sb))
    base = {m: lean_from_sides(sa[m][1], sb[m][1]) for m in minutes}
    v2 = {r["m"]: r for r in leanv2.replay(data, minutes, base)}
    return {"day": day, "data": data, "base": base, "v2": v2, "levels": _levels(root, day),
            "close": close_min(day, evs), "events": events.on_day(day, evs if evs is not None else events._cached_events())}


def _levels(root: Path, day: str) -> Optional[dict]:
    """SPY's flip and walls: the before-the-open read when there is one, else the saved card."""
    from tracker import keylevels
    card = (read_json(root / "levels" / ("%s.json" % day)) or {}).get("SPY")
    if not isinstance(card, dict) or card.get("error"):
        return None
    pre = keylevels.premarket_read(card, day)
    src = (pre or {}).get("v1") or card
    out = {k: src.get(k) for k in ("flip", "call_wall", "put_wall")}
    return out if any(out.values()) else None


def _latest(series: dict, m: int) -> Optional[tuple[int, dict]]:
    """The latest change at or before m in {minute: lean dict}: (minute it changed, lean)."""
    last, since = None, None
    for t in sorted(series):
        if t > m:
            break
        key = (series[t]["lean"], series[t]["weight"], series[t]["posture"])
        if key != last:
            last, since = key, t
    return (since, series[since]) if since is not None else None


# ---- facts at one step ----

def facts_at(ctx: dict, m: int) -> dict:
    """{fact id: fact} at minute m, from bars and flow up to m only."""
    data, close = ctx["data"], ctx["close"]
    out: dict = {}

    def add(fid: str, **fact) -> None:
        out[fid] = {"id": fid, **fact}
    ph = phase_at(m, close)
    add("phase:%s" % ph, kind="phase", phase=ph, at=m)
    spy = [r for r in data["spy"] if bar_min(r) + BAR_MIN <= m]
    lean = _latest(ctx["base"], m)
    if lean:
        t, x = lean
        add("lean1:%s:%s:%s" % (x["lean"], x["weight"], x["posture"]), kind="lean1", at=t, lean=x["lean"],
            weight=x["weight"], posture=x["posture"], rule=x["rule"])
    v2 = _latest({k: r["read"] for k, r in ctx["v2"].items()}, m)
    if v2:
        t, x = v2
        add("lean2:%s:%s:%s" % (x["lean"], x["weight"], x["posture"]), kind="lean2", at=t, word=leanv2.word(x))
    lv = ctx["levels"] or {}
    if spy and lv.get("flip"):
        side, at = None, None
        for r in spy:
            s = "above" if r["close"] > lv["flip"] else "below"
            if s != side:
                side, at = s, bar_min(r) + BAR_MIN
        add("flip:%s" % side, kind="flip", side=side, at=at, level=lv["flip"])
    for name, key, hit in (("call", "call_wall", lambda r, w: r["high"] >= w), ("put", "put_wall", lambda r, w: r["low"] <= w)):
        w = lv.get(key)
        first = next((r for r in spy if w and hit(r, w)), None)
        if first is not None:
            past = first is spy[0] and (first["low"] > w if name == "call" else first["high"] < w)
            add("wall:%s" % name, kind="wall", wall=name, level=w, at=bar_min(first) + BAR_MIN, opened_past=past)
    vx = leanv2.vix_input(data["vix"], m)
    if vx["value"] < 0:
        add("vix:jump", kind="vix", pct=vx["pct"], at=m)
    for w in data["macro"]:
        if w["start"] <= m <= w["end"]:
            add("macro:open:%s" % w["kind"], kind="macro", state="open", label=w["label"], start=w["start"], end=w["end"], at=m)
        elif m > w["end"] and w["end"] >= OPEN_MIN:
            add("macro:closed:%s" % w["kind"], kind="macro", state="closed", label=w["label"], at=w["end"])
    big = _biggest_flow(data["flow"], m)
    if big:
        add("flow:big:%d" % big["at"], kind="flow", **big)
    if m >= OPEN_MIN + STEP_MIN:
        sec = leanv2.sector_input(data["sectors"], m)
        if sec.get("spread") is not None:
            who = "tech" if sec["value"] > 0 else "defensive" if sec["value"] < 0 else "even"
            add("lead:%s" % who, kind="lead", who=who, spread=sec["spread"], at=m)
    if spy:
        d = (spy[-1]["close"] - spy[0]["open"]) / spy[0]["open"] * 100
        bucket = round(d / DRIFT_STEP_PCT) * DRIFT_STEP_PCT
        add("drift:%+.1f" % bucket, kind="drift", pct=round(d, 2), at=bar_min(spy[-1]) + BAR_MIN)
    if ph == "range_set" and spy:
        rng = opening_range(data["spy"], data["or_minutes"])
        if rng:
            out["phase:range_set"]["range"] = [rng["low"], rng["high"]]
    return out


def _biggest_flow(ticks: dict, m: int) -> Optional[dict]:
    """The 5-minute window (by start) with the largest SPY + QQQ net premium so far, if FLOW_BIG_USD or more."""
    buckets: dict = {}
    for sym, rows in ticks.items():
        for t, v in rows:
            if t <= m * 60:
                b = t // 60 // STEP_MIN * STEP_MIN
                buckets[b] = buckets.get(b, 0) + v
    if not buckets:
        return None
    b, v = max(buckets.items(), key=lambda kv: abs(kv[1]))
    if abs(v) < FLOW_BIG_USD:
        return None
    return {"at": b, "usd": round(v), "symbols": " + ".join(sorted(ticks))}


# ---- words ----

def _lean_words(f: dict) -> str:
    w = WORD.get(f["lean"], "Neither") + (" (half)" if f["weight"] == "half" else "")
    return w + (", sit aside" if f.get("posture") == "sit_aside" else "")


def sentence(f: dict, gone: bool = False, first: bool = False) -> str:
    """One plain sentence for a fact (gone: it just stopped being true; first: the day's first fact of its kind)."""
    k, at = f["kind"], hm12(f["at"]) if f.get("at") is not None else ""
    if k == "lean1":
        lead = "First lean read at %s is %s." if first else "Lean turned %s at %s."
        args = (at, _lean_words(f)) if first else (_lean_words(f), at)
        return (lead % args)[:-1] + ": " + f["rule"].rstrip(".") + "."
    if k == "lean2":
        return "Lean v2 at %s: %s." % (at, f["word"])
    if k == "flip":
        if f["side"] == "below" and first:
            return "SPY is below the flip (%.2f) at %s: dealers tend to push moves further." % (f["level"], at)
        if f["side"] == "below":
            return "SPY lost the flip (%.2f) at %s: dealers now push moves further." % (f["level"], at)
        return "SPY is above the flip (%.2f) since %s: dealer hedging tends to slow moves." % (f["level"], at)
    if k == "wall":
        what = "moves up often stall there" if f["wall"] == "call" else "dips often stall there"
        if f.get("opened_past"):
            return "SPY opened %s the %s wall (%.2f)." % ("above" if f["wall"] == "call" else "below", f["wall"], f["level"])
        return "SPY touched the %s wall (%.2f) at %s: %s." % (f["wall"], f["level"], at, what)
    if k == "vix":
        if gone:
            return "VIX eased back under +%.0f%% today." % leanv2.VIX_RISK_OFF_PCT
        return "VIX is up %.0f%% today at %s: risk-off." % (f["pct"], at)
    if k == "macro":
        if f["state"] == "open":
            return "%s window open (%s to %s): sit aside." % (f["label"], hm12(f["start"]), hm12(f["end"]))
        return "%s window closed at %s." % (f["label"], at)
    if k == "flow":
        side = "to calls" if f["usd"] >= 0 else "to puts"
        return "Biggest 5-minute flow so far: %s %s net %s in the 5 minutes from %s." % (f["symbols"], leanv2._usd(f["usd"]), side, at)
    if k == "lead":
        return {"tech": "Tech took the lead over defensives at %s.", "defensive": "Defensives took the lead over tech at %s.",
                "even": "Tech and defensives are even again at %s."}[f["who"]] % at
    if k == "drift":
        return "SPY is %s %.1f%% from the open." % ("up" if f["pct"] >= 0 else "down", abs(f["pct"]))
    return ""


def phase_sentence(f: dict, ctx: dict, facts: dict) -> str:
    p, close = f["phase"], ctx["close"]
    if p == "pre_open":
        evs = [e["label"] for e in ctx["events"] if e["kind"] != "holiday"]
        return "Before the open: %s." % ("; ".join(evs) if evs else "no scheduled releases today")
    if p == "open":
        return "Market open at 9:30 AM. The opening range sets by %s." % hm12(OPEN_MIN + ctx["data"]["or_minutes"])
    if p == "range_set":
        r = f.get("range")
        return "Range set at 10:00 AM" + (": SPY %.2f to %.2f." % tuple(r) if r else ".")
    if p == "lunch":
        return "Lunch at 12:00 PM: moves often thin out."
    if p == "power_hour":
        return "Power hour at 3:00 PM."
    drift = next((x for x in facts.values() if x["kind"] == "drift"), None)
    early = " (early close)" if close != 16 * 60 else ""
    end = " SPY finished %s %.1f%% from the open." % ("up" if drift["pct"] >= 0 else "down", abs(drift["pct"])) if drift else ""
    return "Closed at %s%s.%s" % (hm12(close), early, end)


def story_gap(last_line: Optional[int], m: int) -> int:
    """Minutes since the last line; large when there was none."""
    return m - last_line if isinstance(last_line, int) else 10 ** 6


def _worth(f: dict, new: list, prev: dict, facts: dict) -> bool:
    """Lean v2 is said only when it reads differently from the lean; "even" sectors only when one side was
    leading before."""
    if f["kind"] == "lean2":
        if f["id"].endswith(":sit_aside") and any(x["kind"] == "macro" for x in new):
            return False                # the window's own sentence already says sit aside
        one = next((x for x in facts.values() if x["kind"] == "lean1"), None)
        return not (one and f["id"].split(":", 1)[1] == one["id"].split(":", 1)[1])
    if f["kind"] == "lead" and f["who"] == "even":
        return any(x["kind"] == "lead" and x["who"] != "even" for x in prev.values())
    return True


PRIORITY = ("macro", "lean1", "flip", "wall", "vix", "lean2", "flow", "lead")


def make_line(m: int, facts: dict, prev: dict, ctx: dict, last_line: Optional[int] = None) -> Optional[dict]:
    """The line for one step, or None when nothing new is worth saying. prev: the facts at the last step that
    changed the hash; last_line: the minute of the last line published."""
    new = [f for fid, f in facts.items() if fid not in prev]
    gone = [f for fid, f in prev.items() if fid not in facts and f["kind"] == "vix"]
    phase = next((f for f in new if f["kind"] == "phase"), None)
    events_new = sorted((f for f in new if f["kind"] in PRIORITY and _worth(f, new, prev, facts)),
                        key=lambda f: PRIORITY.index(f["kind"]))
    quiet = [f for f in new if f["kind"] in PRIORITY and f not in events_new]
    texts, cites = [], []
    if phase:
        trigger = "phase_change"
        texts.append(phase_sentence(phase, ctx, facts))
        cites.append(phase["id"])
        if phase["phase"] == "closed":
            cites += [f["id"] for f in facts.values() if f["kind"] == "drift"]
    elif events_new or gone:
        trigger = "event"
    elif quiet:
        return None                     # only facts not worth a line (they still move the hash)
    elif any(f["kind"] == "drift" for f in new) and phase_at(m, ctx["close"]) not in ("pre_open", "closed"):
        trigger = "cadence"
        d = next(f for f in new if f["kind"] == "drift")
        lean = next((f for f in facts.values() if f["kind"] == "lean1"), None)
        if story_gap(last_line, m) < CADENCE_GAP_MIN:
            return None
        texts.append("%s: %s" % (hm12(m), sentence(d)))
        if lean:
            texts[-1] = texts[-1].rstrip(".") + "; lean %s." % _lean_words(lean)
            cites.append(lean["id"])
        cites.append(d["id"])
    else:
        return None
    for f in events_new:
        if len(texts) >= MAX_SENTENCES:
            break
        texts.append(sentence(f, first=not any(x["kind"] == f["kind"] for x in prev.values())))
        cites.append(f["id"])
    for f in gone:
        if len(texts) < MAX_SENTENCES:
            texts.append(sentence(f, gone=True))
            cites.append(f["id"])
    return {"m": m, "at": hm12(m), "trigger": trigger, "text": " ".join(t for t in texts if t), "cites": cites}


# ---- the timeline ----

def _empty(day: str) -> dict:
    return {"version": VERSION, "day": day, "step": None, "hash": None, "last": {}, "lines": [], "facts": {}}


def _cite_key(fid: str, fact: Optional[dict], m: int) -> str:
    """The stored key of one fact occurrence: its id and the minute it became true ("lean1:calls:full:None@615"),
    so the same id later in the day never overwrites what an earlier line cited."""
    at = (fact or {}).get("at")
    return "%s@%d" % (fid, at if isinstance(at, int) else m)


def advance(story: dict, ctx: dict, upto: int) -> dict:
    """A new story with every step after story["step"] up to minute `upto` processed (the input isn't changed)."""
    lines, facts, last, h = list(story["lines"]), dict(story["facts"]), dict(story["last"]), story["hash"]
    step = story["step"]
    for m in steps(ctx["close"]):
        if (step is not None and m <= step) or m > upto:
            continue
        step = m
        now = facts_at(ctx, m)
        nh = fact_hash(now)
        if nh == h:
            continue
        line = make_line(m, now, last, ctx, lines[-1]["m"] if lines else None)
        if line:
            used = {fid: now.get(fid) or last.get(fid) for fid in line["cites"]}
            keys = [_cite_key(fid, f, m) for fid, f in used.items()]
            lines.append({**line, "cites": keys})
            facts.update({k: f for k, f in zip(keys, used.values()) if f})
        h, last = nh, now
    lines = lines[-MAX_LINES:]
    keep = {fid for ln in lines for fid in ln["cites"]}
    return {**story, "step": step, "hash": h, "last": last, "lines": lines,
            "facts": {k: v for k, v in facts.items() if k in keep and v}}


def _path(day: str) -> Path:
    return store_dir() / ("%s.json" % day)


def _prune(today: dt.date) -> None:
    folder = store_dir()
    if not folder.is_dir():
        return
    cut = (today - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for f in folder.glob("????-??-??.json"):
        if f.stem < cut:
            try:
                f.unlink()
            except OSError as e:
                log.info("story: couldn't remove %s: %s", f.name, e)


def payload(story: dict, now_min: Optional[int], close: int, closed_today: bool = False) -> dict:
    """What the Desk card shows: the latest line, the earlier ones newest first, and where the day is."""
    lines = story["lines"]
    if closed_today:
        state = "market_closed"
    elif now_min is not None and now_min < PRE_OPEN_MIN and not lines:
        state = "pre_open"
    elif now_min is None or now_min >= close:
        state = "after_close"
    else:
        state = "live"
    note = {"market_closed": "Market closed today.", "pre_open": "Nothing yet today."}.get(state)
    if not lines and not note:
        note = "Nothing yet today."
    return {"day": story["day"], "state": state, "note": note, "latest": lines[-1] if lines else None,
            "earlier": list(reversed(lines[:-1])), "facts": story["facts"], "count": len(lines)}


def page(now: Optional[dt.datetime] = None, load: Callable = bars.intraday, or_minutes: int = 30,
         evs: Optional[list] = None, root: Optional[Path] = None) -> dict:
    """/api/commentary and the hub's story topic: today's timeline, brought up to now (saved when it grows)."""
    now = now or clock.now_ny()
    day = now.date().isoformat()
    now_min = now.hour * 60 + now.minute
    if events.session_bounds(day, evs) is None:
        return payload(_empty(day), now_min, 16 * 60, closed_today=True)
    close = close_min(day, evs)
    saved = read_json(_path(day))
    story = saved if isinstance(saved, dict) and saved.get("version") == VERSION and saved.get("day") == day else _empty(day)
    upto = now_min - STEP_LAG_MIN if now_min < close + STEP_LAG_MIN else close
    due = [m for m in steps(close) if m <= upto and (story["step"] is None or m > story["step"])]
    if due:
        root = root or skills.TRADER
        memo: dict = {}

        def rows(sym: str) -> list[dict]:
            if sym not in memo:
                memo[sym] = load(sym, day)
            return memo[sym]
        try:
            ctx = context(day, rows, root, or_minutes, evs)
        except bars.BarsError as e:
            log.warning("story: %s", e)
            return {**payload(story, now_min, close), "error": "Couldn't read SPY / QQQ bars right now."}
        new = advance(story, ctx, upto)
        if new != story:
            write_json(_path(day), new)
            _prune(now.date())
        story = new
    return payload(story, now_min, close)
