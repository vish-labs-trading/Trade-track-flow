"""Which reads help: scores the app's own market reads against what the market did next, beside a plain baseline.

Engines scored
- lean_or30 / lean_or15: the index lean (rules R1-R6) with a 30- or 15-minute opening range, replayed from SPY's
  and QQQ's 5-minute bars, so it has history from the first run (Yahoo keeps about 60 days; finished days are
  saved in trader/engines/<day>.json and kept after that).
- lean_v2: the 30-minute lean lowered (never flipped) by leanv2's checks, scored on the same slots and baseline.
  Added to saved days without touching their v1 reads (its own V2_VERSION); a check with no data that day counts
  0, and the report says how many sessions had each check.
- gamma_regime: the 9:00 key-levels regime per index. Positive says today's range will be smaller than the
  average of the 5 sessions before; negative says larger.
- room_tight / stretched: recorded when an options card shows the tag (one per symbol, tag and 30-minute slot).

How a read is scored
- Read unit: fixed slots 30 minutes apart (10:00 ... 15:30). The read is the lean on the bar that closed at the
  slot. Slots, not every bar: bars 5 minutes apart scored over 30 minutes would overlap and make the counts look
  surer than they are. The +30 score drives the verdict; +60 windows overlap by half and are shown for reference.
- The move is the average % change of SPY and QQQ: right if >= FLAT_PCT the read's way, wrong if >= FLAT_PCT
  against, flat otherwise. Rate = right / (right + wrong). "Neither" is no read, not wrong. A read with no bar
  30 / 60 minutes later (late slot, early close) is unscored (None), never counted as wrong.
- Baselines: the lean against "the side of the first 30 minutes" (open to the 10:00 close, held all day), scored
  on the SAME slots where the lean made a call (matched), so both rates cover the same moments; the gamma regime
  against "yesterday's range" (bigger than its 5-day average -> says larger again). The 10:00 slot can't carry a
  30-minute-range read (its bar is still inside the range); it is there for the 15-minute version.
- Gamma is scored on the whole session's range (built from 5-minute bars), once the day is over.
- Saved day files carry RULES_VERSION and are rebuilt from bars when the rules change. Recorded tag reads keep
  their result once it is final, so they outlive Yahoo's ~60 days of 5-minute bars.
- Verdict: "collecting" until MIN_SESSIONS sessions and MIN_READS scored reads. Then "helps" if its 95% range
  sits wholly above the baseline's, "worse" if wholly below, "no_better" if they overlap.

Information only: no score changes a signal.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from tracker import bars, clock, events, freshness, keylevels, leanv2, playedge, skills, tape
from tracker.leanline import day_bars, sides
from tracker.signals import BAR_MIN, CLOSE_MIN, OPEN_MIN, bar_min
from tracker.tradectx import lean_from_sides

log = logging.getLogger(__name__)

SLOTS = tuple(range(10 * 60, 15 * 60 + 31, 30))
HORIZONS = {"m30": 30, "m60": 60}
FLAT_PCT = 0.05
MIN_SESSIONS = 20
MIN_READS = 100
GAMMA_DAYS = 5
DONE_MIN = 16 * 60 + 15          # a day's file is saved after this, once every slot can be scored
CACHE_S = 300
SOURCE = "Yahoo 5-minute and daily bars (delayed)"
RULES_VERSION = 2                # bump when a scoring rule changes, so saved days are rebuilt
DIRECTIONAL = ("calls", "puts", "smaller", "larger", "stall", "revert")

LABELS = {
    "lean_or30": ("Index lean (30-min range)", "Side of the first 30 minutes"),
    "lean_or15": ("Index lean (15-min range)", "Side of the first 30 minutes"),
    "lean_cooldown": ("Index lean, no straight reversals (30-min range)", "Side of the first 30 minutes"),
    "lean_v2": ("Lean v2: the lean lowered by flow, gamma, VIX, sectors, macro and traps (30-min range)",
                "Side of the first 30 minutes"),
    "gamma_regime": ("Gamma regime (range size)", "Yesterday's range"),
    "room_tight": ("ROOM TIGHT (stalls before the wall)", None),
    "stretched": ("STRETCHED (moves back toward yesterday's close)", None),
}
_cache: dict = {}


def store_dir() -> Path:
    return skills.TRADER / "engines"


def _hm(m: int) -> str:
    return "%d:%02d" % (m // 60, m % 60)


def closes_at(rows: list[dict]) -> dict[int, float]:
    """{minute the bar closed: close} for regular-hours bars."""
    return {bar_min(r) + BAR_MIN: r["close"] for r in rows if OPEN_MIN <= bar_min(r) < CLOSE_MIN}


def pct(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None or not a else (b - a) / a * 100


def judge(claim: Optional[str], move: Optional[float]) -> Optional[str]:
    """right / wrong / flat for a calls or puts read and a % move; None when there is no read or no move."""
    if move is None or claim not in ("calls", "puts"):
        return None
    s = move if claim == "calls" else -move
    return "right" if s >= FLAT_PCT else "wrong" if s <= -FLAT_PCT else "flat"


def _avg_move(closes: list[dict[int, float]], m: int, h: int) -> Optional[float]:
    moves = [pct(c.get(m), c.get(m + h)) for c in closes]
    return None if any(x is None for x in moves) else sum(moves) / len(moves)


def _scored(claim: str, closes: list[dict[int, float]], m: int, extra: dict) -> dict:
    out = {"at": _hm(m), "claim": claim, **extra}
    for key, h in HORIZONS.items():
        out[key] = judge(claim, _avg_move(closes, m, h))
    return out


def _open30_side(rows: list[list[dict]]) -> str:
    moves = []
    for r in rows:
        c = closes_at(r)
        moves.append(pct(r[0]["open"], c.get(OPEN_MIN + 30)) if r else None)
    if any(x is None for x in moves):
        return "neither"
    avg = sum(moves) / len(moves)
    return "calls" if avg > 0 else "puts" if avg < 0 else "neither"


def lean_day(spy: list[dict], qqq: list[dict], day: str) -> dict:
    """Every slot's read for each lean engine and the baseline, scored at +30 and +60 minutes."""
    a, b = day_bars(spy, day), day_bars(qqq, day)
    closes = [closes_at(a), closes_at(b)]
    out: dict = {}
    for name, minutes in (("lean_or30", 30), ("lean_or15", 15)):
        sa, sb = sides(a, minutes), sides(b, minutes)
        reads = []
        for m in SLOTS:
            if m in sa and m in sb:
                lean = lean_from_sides(sa[m][1], sb[m][1])
                extra = {"weight": lean["weight"], "rule_id": lean["rule_id"]}
                reads.append(_scored(lean["lean"] or "neither", closes, m, extra))
            else:
                reads.append(_scored("neither", closes, m, {}))
        out[name] = reads
    out["lean_cooldown"] = _cooldown_reads(a, b, closes)
    base = _open30_side([a, b])
    out["open30"] = [_scored(base if m in closes[0] else "neither", closes, m, {}) for m in SLOTS]
    return out


def _cooldown_reads(a: list[dict], b: list[dict], closes: list) -> list[dict]:
    """The 30-minute-range lean replayed bar by bar with the no-reversal cooldown (tape.cooled), read at the slots."""
    sa, sb = sides(a, 30), sides(b, 30)
    minutes = sorted(set(sa) & set(sb))
    leans = dict(zip(minutes, tape.cooled([lean_from_sides(sa[m][1], sb[m][1]) for m in minutes])))
    return [_scored(leans[m]["lean"] or "neither", closes, m, {"rule_id": leans[m]["rule_id"]}) if m in leans
            else _scored("neither", closes, m, {}) for m in SLOTS]


def lean_v2_day(spy: list[dict], qqq: list[dict], day: str, rows: Callable[[str], list[dict]],
                root: Path, evs: Optional[list] = None) -> tuple[Optional[dict], bool]:
    """Lean v2 (leanv2) at each slot with the 30-minute range, scored like the lean, plus which of its checks had
    data that day. Returns (part to merge into the day, final?); (None, False) when SPY or QQQ has no bars."""
    data = leanv2.day_data(day, spy, qqq, rows, root, 30, evs)
    a, b = data["spy"], data["qqq"]
    if not a or not b:
        return None, False
    closes = [closes_at(a), closes_at(b)]
    sa, sb = sides(a, 30), sides(b, 30)
    reads = []
    for m in SLOTS:
        if m in sa and m in sb:
            r = leanv2.combine(lean_from_sides(sa[m][1], sb[m][1]), leanv2.inputs_at(data, m))
            reads.append(_scored(r["lean"] or "neither", closes, m, {"weight": r["weight"], "rule_id": r["rule_id"],
                                                                      "lowered_by": r["lowered_by"]}))
        else:
            reads.append(_scored("neither", closes, m, {}))
    return {"lean_v2": reads, "v2_inputs": leanv2.available(data), "v2_version": leanv2.V2_VERSION}, not data["errors"]


def tally(reads: list[dict], key: str) -> dict:
    """Counts, rate (right / (right + wrong), %) and its Wilson 95% range."""
    n = {"right": 0, "wrong": 0, "flat": 0, "no_read": 0, "unscored": 0}
    for r in reads:
        if r.get("claim") not in DIRECTIONAL:
            n["no_read"] += 1
        elif r.get(key) is None:
            n["unscored"] += 1
        else:
            n[r[key]] += 1
    scored = n["right"] + n["wrong"]
    return {**n, "scored": scored, "rate": round(n["right"] / scored * 100, 1) if scored else None,
            "range": list(playedge.wilson(n["right"], scored))}


def verdict(eng: dict, base: Optional[dict], sessions: int) -> str:
    if sessions < MIN_SESSIONS or eng["scored"] < MIN_READS:
        return "collecting"
    if not base or not base.get("scored"):
        return "no_baseline"
    (elo, ehi), (blo, bhi) = eng["range"], base["range"]
    return "helps" if elo > bhi else "worse" if ehi < blo else "no_better"


# ---- gamma regime ----

def _range_pct(row: dict) -> Optional[float]:
    return (row["high"] - row["low"]) / row["open"] * 100 if row.get("open") else None


def gamma_read(daily: list[dict], day: str, regime: Optional[str]) -> Optional[dict]:
    """Was today's range smaller (positive gamma) or larger (negative) than the 5 sessions before? And the baseline:
    yesterday's range against its own 5-day average, carried into today."""
    if regime not in ("positive", "negative"):
        return None
    rows = sorted((r for r in daily if r["date"] <= day), key=lambda r: r["date"])
    if not rows or rows[-1]["date"] != day or len(rows) < GAMMA_DAYS + 1:
        return None
    rng = [_range_pct(r) for r in rows]
    if any(x is None for x in rng[-(GAMMA_DAYS + 1):]):
        return None
    today, avg = rng[-1], sum(rng[-(GAMMA_DAYS + 1):-1]) / GAMMA_DAYS

    def result(claim: Optional[str]) -> Optional[str]:
        if claim is None:
            return None
        if today == avg:
            return "flat"
        return "right" if (today < avg) == (claim == "smaller") else "wrong"
    claim = "smaller" if regime == "positive" else "larger"
    base_claim = None
    if len(rows) >= GAMMA_DAYS + 2 and all(x is not None for x in rng[-(GAMMA_DAYS + 2):-1]):
        yday, yavg = rng[-2], sum(rng[-(GAMMA_DAYS + 2):-2]) / GAMMA_DAYS
        base_claim = "larger" if yday > yavg else "smaller"
    return {"day": day, "regime": regime, "claim": claim, "today_pct": round(today, 2), "avg_pct": round(avg, 2),
            "result": result(claim), "base_claim": base_claim, "base_result": result(base_claim)}


def daily_from_5m(rows: list[dict]) -> list[dict]:
    """Regular-hours open / high / low / close per day, built from 5-minute bars (Yahoo's daily series can skip a
    day; the 5-minute one is the same data the lean uses)."""
    by: dict = {}
    for r in rows:
        if OPEN_MIN <= bar_min(r) < CLOSE_MIN:
            by.setdefault(r["t"][:10], []).append(r)
    return [{"date": d, "open": b[0]["open"], "high": max(x["high"] for x in b), "low": min(x["low"] for x in b),
             "close": b[-1]["close"]} for d, b in sorted(by.items()) if len(b) >= 12]


def gamma_history(now: dt.datetime, load: Callable = bars.intraday) -> list[dict]:
    """One read per index per finished day that has a 9:00 key-levels file. Results are saved in
    gamma-<day>.json, so they outlive the 5-minute bars they were scored from."""
    folder = skills.TRADER / "levels"
    if not folder.exists():
        return []
    today = now.date().isoformat()
    ref = (now.date() - dt.timedelta(days=1)).isoformat()
    out, daily = [], {}
    for f in sorted(folder.glob("*.json")):
        day = f.stem
        if day >= today:            # score a day once it is over and the next has begun
            continue
        spath = store_dir() / ("gamma-%s.json" % day)
        try:
            saved = json.loads(spath.read_text()) if spath.exists() else {}
            levels = json.loads(f.read_text())
        except (OSError, ValueError) as e:
            log.warning("engines: skipped %s: %s", f.name, e)
            continue
        fresh = {}
        for sym, lv in levels.items():
            pre = keylevels.premarket_read(lv, day) if isinstance(lv, dict) else None
            if not pre:
                continue      # only a regime worked out before the open is a forecast
            r = saved.get(sym)
            if r is None:
                if sym not in daily:
                    try:
                        daily[sym] = daily_from_5m(load(sym, ref))
                    except bars.BarsError as e:
                        log.warning("engines: no bars for %s: %s", sym, e)
                        daily[sym] = []
                r = gamma_read(daily[sym], day, pre["regime"])
                if r:
                    fresh[sym] = r
            if r:
                out.append({**r, "symbol": sym})
        if fresh:
            spath.parent.mkdir(parents=True, exist_ok=True)
            spath.write_text(json.dumps({**saved, **fresh}))
    return out


# ---- recorded badges ----

def record_badges(symbol: str, kind: str, spot: Optional[float], prev_close: Optional[float], walls: dict,
                  tags: list[dict], now: dt.datetime) -> None:
    """Save ROOM TIGHT / STRETCHED reads from an options card, once per symbol, tag and 30-minute slot."""
    mins = now.hour * 60 + now.minute
    if not spot or not (OPEN_MIN <= mins < CLOSE_MIN):
        return
    names = {t.get("tag") for t in tags or []}
    want = []
    wall = (walls or {}).get("call_wall" if kind == "call" else "put_wall")
    if "ROOM TIGHT" in names and wall:
        want.append({"engine": "room_tight", "kind": kind, "wall": wall})
    if "STRETCHED" in names and prev_close:
        want.append({"engine": "stretched", "prev_close": prev_close})
    if not want:
        return
    day, slot = now.date().isoformat(), mins - mins % 30
    path = store_dir() / ("reads-%s.jsonl" % day)
    seen = set()
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
                seen.add((r["engine"], r["symbol"], r["slot"]))
            except (ValueError, KeyError):
                continue
    new = [{**w, "symbol": symbol, "day": day, "slot": slot, "m": mins - mins % BAR_MIN, "spot": spot}
           for w in want if (w["engine"], symbol, slot) not in seen]
    if not new:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        for r in new:
            fh.write(json.dumps(r) + "\n")


def score_record(rec: dict, rows: list[dict]) -> Optional[str]:
    """room_tight: right if no 5-minute close went past the wall in the next 60 minutes.
    stretched: right if price moved back toward yesterday's close by FLAT_PCT within 60 minutes."""
    day = rec.get("day")
    closes = closes_at([r for r in rows if not day or r["t"][:10] == day])
    m, end = rec["m"], rec["m"] + 60
    if end not in closes:
        return None
    if rec["engine"] == "room_tight":
        window = [c for t, c in closes.items() if m < t <= end]
        past = any(c > rec["wall"] for c in window) if rec["kind"] == "call" else any(c < rec["wall"] for c in window)
        return "wrong" if past else "right"
    if rec["engine"] == "stretched":
        move = pct(rec["spot"], closes[end])
        toward = -1 if rec["spot"] > rec["prev_close"] else 1
        return judge("calls", move * toward)
    return None


def _rec_key(rec: dict) -> str:
    return "%s|%s|%s" % (rec["engine"], rec["symbol"], rec["slot"])


def recorded(now: dt.datetime, load: Callable = bars.intraday) -> list[dict]:
    """Every recorded tag read with its result. A final result is saved in scores-<day>.json; the rest are scored
    from the 5-minute bars Yahoo still has (a read whose bars are gone stays unscored)."""
    folder = store_dir()
    if not folder.exists():
        return []
    today = now.date().isoformat()
    ref = (now.date() - dt.timedelta(days=1)).isoformat()
    out, cache = [], {}
    for f in sorted(folder.glob("reads-*.jsonl")):
        day = f.stem[6:]
        spath = folder / ("scores-%s.json" % day)
        try:
            saved = json.loads(spath.read_text()) if spath.exists() else {}
        except (OSError, ValueError) as e:
            log.warning("engines: rescoring %s: %s", spath.name, e)
            saved = {}
        fresh = {}
        for line in f.read_text().splitlines():
            try:
                rec = json.loads(line)
                key = _rec_key(rec)
                result = saved.get(key)
                if result is None:
                    asked = day if day == today else ref
                    if (rec["symbol"], asked) not in cache:
                        cache[(rec["symbol"], asked)] = load(rec["symbol"], asked)
                    result = score_record(rec, cache[(rec["symbol"], asked)])
                    if result is not None:
                        fresh[key] = result
                out.append({**rec, "claim": "stall" if rec["engine"] == "room_tight" else "revert", "result": result})
            except (ValueError, KeyError, bars.BarsError) as e:
                log.warning("engines: skipped a recorded read in %s: %s", f.name, e)
        if fresh:
            spath.write_text(json.dumps({**saved, **fresh}))
    return out


# ---- history and report ----

def _available_days(now: dt.datetime, load: Callable) -> list[str]:
    days = set()
    for asked in ((now.date() - dt.timedelta(days=1)).isoformat(), now.date().isoformat()):
        try:
            days |= {r["t"][:10] for r in load("SPY", asked) if OPEN_MIN <= bar_min(r) < CLOSE_MIN}
        except bars.BarsError as e:
            log.warning("engines: %s", e)
    if store_dir().exists():
        days |= {f.stem for f in store_dir().glob("????-??-??.json")}
    return sorted(d for d in days if d <= now.date().isoformat())


def lean_history(now: dt.datetime, load: Callable = bars.intraday, days: Optional[list[str]] = None) -> dict:
    """{day: lean_day(...)}: finished days from the store, the rest replayed from bars (and saved once finished)."""
    today = now.date().isoformat()
    finished = now.hour * 60 + now.minute >= DONE_MIN
    ref = (now.date() - dt.timedelta(days=1)).isoformat()   # any recent past day returns the whole 60-day set
    memo: dict = {}

    def rows(sym: str, day: str) -> list[dict]:
        asked = day if day == today else ref
        if (sym, asked) not in memo:
            memo[(sym, asked)] = load(sym, asked)
        return memo[(sym, asked)]
    def with_v2(res: dict, day: str) -> tuple[dict, bool]:
        """Adds lean v2 when it is missing or from older checks (v1 reads are left as they are). True if added
        and final, so the day file is saved again."""
        if res.get("v2_version") == leanv2.V2_VERSION:
            return res, False
        try:
            part, final = lean_v2_day(rows("SPY", day), rows("QQQ", day), day, lambda s: rows(s, day),
                                      store_dir().parent)
        except bars.BarsError as e:
            log.warning("engines: lean v2 for %s: %s", day, e)
            return res, False
        return ({**res, **part}, final) if part else (res, False)
    out = {}
    for day in days if days is not None else _available_days(now, load):
        path = store_dir() / ("%s.json" % day)
        save = day < today or finished
        half = events.close_time(day) != "16:00"   # saved before the lean stopped at 1:00 PM: rebuilt once
        keep = None
        if path.exists():
            try:
                saved = json.loads(path.read_text())
                if saved.get("rules_version") == RULES_VERSION and half and not saved.get("early_cut"):
                    keep = saved
                elif saved.get("rules_version") == RULES_VERSION:
                    saved, again = with_v2(saved, day)
                    out[day] = saved
                    if again and save:
                        path.write_text(json.dumps(saved))
                    continue
            except (OSError, ValueError, AttributeError) as e:
                log.warning("engines: rebuilding %s: %s", path.name, e)
        try:
            res = lean_day(rows("SPY", day), rows("QQQ", day), day)
        except bars.BarsError as e:
            log.warning("engines: no bars for %s: %s", day, e)
            if keep is not None:
                out[day] = keep                        # can't rebuild the half day: keep what was saved
            continue
        if not any(r["claim"] != "neither" or r["m30"] for r in res["open30"]):
            if keep is not None:
                out[day] = keep
            continue                                   # no bars for this day
        if half:
            res = {**res, "early_cut": True}
        res, final = with_v2({**res, "rules_version": RULES_VERSION}, day)
        if not final:
            res = {k: v for k, v in res.items() if k != "v2_version"}   # worked out again next time
        out[day] = res
        if save:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(res))
    return out


def matched(reads: list[dict], base: list[dict], key: str) -> list[dict]:
    """The baseline's reads on only the slots where the engine made a scored call."""
    return [b for e, b in zip(reads, base) if e.get("claim") in DIRECTIONAL and e.get(key) is not None]


def _lean_engine(name: str, days: dict) -> dict:
    days = {k: d for k, d in days.items() if name in d}     # lean v2 is missing on days it couldn't be worked out
    reads, base30, base60, every = [], [], [], []
    ahead = behind = tied = no_read = 0
    for d in days.values():
        e, b = d.get(name, []), d.get("open30", [])
        reads += e
        every += b
        mb = matched(e, b, "m30")
        base30 += mb
        base60 += matched(e, b, "m60")
        te, tb = tally(e, "m30"), tally(mb, "m30")
        if not te["scored"]:
            no_read += 1
        elif not tb["scored"] or te["right"] == tb["right"]:
            tied += 1
        elif te["right"] > tb["right"]:
            ahead += 1
        else:
            behind += 1
    m30, m60 = tally(reads, "m30"), tally(reads, "m60")
    b30, b60 = tally(base30, "m30"), tally(base60, "m60")
    sessions = len(days)
    return {"engine": name, "label": LABELS[name][0], "baseline_label": LABELS[name][1] + " (same slots)",
            "sessions": sessions, "main_label": "+30 min", "main": m30, "m30": m30, "m60": m60,
            "baseline": {"m30": b30, "m60": b60, "main": b30, "every_slot": tally(every, "m30")},
            "days": {"ahead": ahead, "behind": behind, "tied": tied, "no_read": no_read},
            "verdict": verdict(m30, b30, sessions)}


def _v2_engine(days: dict) -> dict:
    """lean_v2 scored like the lean, with how many sessions each of its checks had data."""
    out = _lean_engine("lean_v2", days)
    have = [d.get("v2_inputs") or {} for d in days.values() if "lean_v2" in d]
    lowered: dict = {}
    for d in days.values():
        for r in d.get("lean_v2", []):
            for n in r.get("lowered_by") or []:
                lowered[n] = lowered.get(n, 0) + 1
    return {**out, "inputs_available": {n: sum(1 for h in have if h.get(n)) for n in leanv2.INPUTS},
            "lowered": lowered}


def _simple_engine(name: str, reads: list[dict], base: Optional[list[dict]], horizon: str) -> dict:
    main = tally(reads, "result")
    b = tally(base, "result") if base is not None else None
    sessions = len({r["day"] for r in reads})
    return {"engine": name, "label": LABELS[name][0], "baseline_label": LABELS[name][1], "sessions": sessions,
            "main_label": horizon, "main": main, "baseline": {"main": b} if b else None, "days": None,
            "verdict": verdict(main, b, sessions)}


def report(days: dict, gamma: list[dict], records: list[dict]) -> dict:
    gamma_base = [{"claim": g["base_claim"], "result": g["base_result"], "day": g["day"]} for g in gamma]
    engines = [_lean_engine("lean_or30", days), _lean_engine("lean_or15", days), _lean_engine("lean_cooldown", days),
               _v2_engine(days),
               _simple_engine("gamma_regime", gamma, gamma_base, "whole day"),
               _simple_engine("room_tight", [r for r in records if r["engine"] == "room_tight"], None, "+60 min"),
               _simple_engine("stretched", [r for r in records if r["engine"] == "stretched"], None, "+60 min")]
    return {"engines": engines, "min_sessions": MIN_SESSIONS, "min_reads": MIN_READS, "flat_pct": FLAT_PCT,
            "first_day": min(days) if days else None, "last_day": max(days) if days else None,
            "basis": "Reads every 30 minutes, scored on SPY and QQQ's average move. Right ÷ (right + wrong); "
                     "moves under %.2f%% count as flat." % FLAT_PCT}


def _levels_report(now: dt.datetime) -> Optional[dict]:
    """Key levels v1 against v2 (levelscore); None if it can't be worked out right now."""
    from tracker import levelscore     # imports this module
    try:
        return levelscore.report(levelscore.history(now))
    except Exception as e:  # noqa: BLE001 - one section failing must not take the scorecard down
        log.warning("engines: levels v1/v2: %r", e)
        return None


def page(now: Optional[dt.datetime] = None) -> dict:
    """The scorecard for the Results view, cached CACHE_S."""
    now = now or clock.now_ny()
    hit = _cache.get("v")
    if hit and time.time() - hit[0] < CACHE_S:
        return hit[1]
    try:
        days = lean_history(now)
    except bars.BarsError as e:
        log.warning("engines: %s", e)
        return {"error": "Couldn't read SPY / QQQ bars right now.", "freshness": freshness.stamp(SOURCE, None, now, 0, delayed=True)}
    out = report(days, gamma_history(now), recorded(now))
    out = {**out, "levels": _levels_report(now)}
    last = out["last_day"]
    as_of = dt.datetime.combine(dt.date.fromisoformat(last), dt.time(16), clock.NY) if last else None
    out = {**out, "freshness": freshness.same_day(SOURCE, as_of, now, delayed=True) if as_of else freshness.stamp(SOURCE, None, now, 0, delayed=True)}
    _cache["v"] = (time.time(), out)
    return out


_warming = threading.Lock()
VERDICT_REWARM_S = 30 * 60


def cached_verdict(engine: str) -> Optional[str]:
    """That engine's verdict from the last scorecard, without waiting for one: when none is cached (or it is over
    VERDICT_REWARM_S old), one is worked out on a background thread and this answers None ("scoring") until it is ready."""
    hit = _cache.get("v")
    if hit and time.time() - hit[0] < VERDICT_REWARM_S:     # a verdict moves once a day: no need to rebuild often
        return next((e["verdict"] for e in hit[1].get("engines", []) if e["engine"] == engine), None)
    if _warming.acquire(blocking=False):
        def warm() -> None:
            try:
                page()
            except Exception as e:  # noqa: BLE001 - the Desk line just stays without a verdict
                log.warning("engines: warm-up: %r", e)
            finally:
                _warming.release()
        threading.Thread(target=warm, daemon=True, name="engines-warm").start()
    stale = hit[1] if hit else {}
    return next((e["verdict"] for e in stale.get("engines", []) if e["engine"] == engine), None)
