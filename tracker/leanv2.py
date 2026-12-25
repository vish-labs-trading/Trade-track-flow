"""Lean v2: today's index lean (rules R1-R6, leanline) with six optional checks that can only make it more careful.

Each check gives -1 (leans toward puts), 0 or +1 (leans toward calls) with a short reason:
    flow     SPY + QQQ net option premium (calls bought minus puts bought) over the last 30 minutes, from the flow
             day files. Missing files count 0 ("no flow data").
    gamma    SPY's price against the gamma flip worked out before the open, with the regime: above the flip in
             positive gamma +1, below it in negative gamma -1, anything mixed 0.
    vix      VIX's change since yesterday's close: up VIX_RISK_OFF_PCT or more is risk-off (-1). One-sided.
    sectors  XLK's % change minus the average of XLP's and XLV's: tech leading by SECTOR_EDGE_PCT +1, defensives
             leading by as much -1.
    macro    5 minutes before to 15 minutes after a Fed, CPI or jobs release (Fed until 2:45 PM): sit aside.
    trap     a new day high, then a 5-minute close back under the opening-range high within TRAP_BARS bars
             (bull trap, -1); the mirror for lows (bear trap, +1). Counts for TRAP_HOLD_MIN minutes.

How they combine (combine): the R1-R6 read stays the base. A check pointing against the base side lowers its
weight one step (full -> half -> neither); a check agreeing does nothing; a macro window sets "sit aside". The
checks never flip calls to puts or back, and never raise a weight. Every read names the checks that changed it.

Scored separately in enginescore as "lean_v2"; the Desk's lean is unchanged. Information only.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from pathlib import Path
from typing import Callable, Optional

from tracker import bars, events, flow
from tracker.leanline import day_bars
from tracker.signals import BAR_MIN, CLOSE_MIN, OPEN_MIN, bar_min, opening_range
from tracker.skills import read_json

log = logging.getLogger(__name__)

V2_VERSION = 1                  # bump when a check changes, so saved v2 reads are worked out again
INPUTS = ("macro", "trap", "vix", "gamma", "flow", "sectors")   # the order a lowering is credited in
FLOW_SYMBOLS = ("SPY", "QQQ")
FLOW_WINDOW_MIN = 30
FLOW_EDGE_USD = 1_000_000       # net premium that counts as a lean (not tuned: only a few days of files exist)
VIX_SYMBOL = "^VIX"
VIX_RISK_OFF_PCT = 10.0
SECTORS = ("XLK", "XLP", "XLV")
SECTOR_EDGE_PCT = 0.30
MACRO_KINDS = ("fed", "cpi", "jobs")
MACRO_NAMES = {"fed": "Fed decision", "cpi": "CPI", "jobs": "Jobs report"}
MACRO_BEFORE_MIN = 5
MACRO_AFTER_MIN = 15
FED_UNTIL_MIN = 14 * 60 + 45
TRAP_BARS = 2
TRAP_HOLD_MIN = 30
EXTRA_TTL_S = 240               # live: VIX and sector bars (not SPY / QQQ) re-read at most this often (they move in 5-minute bars)
LABEL = {"flow": "flow", "gamma": "gamma", "vix": "VIX risk-off", "sectors": "sectors", "macro": "macro window"}
_extra: dict = {}


def hm12(m: int) -> str:
    h = m // 60
    return "%d:%02d %s" % (h - 12 if h > 12 else h, m % 60, "PM" if h >= 12 else "AM")


def _usd(v: float) -> str:
    a = abs(v)
    return ("+" if v >= 0 else "−") + ("$%.1fM" % (a / 1e6) if a >= 1e6 else "$%.0fK" % (a / 1e3))


def _inp(value: int, reason: str, **extra) -> dict:
    return {"value": value, "reason": reason, **extra}


# ---- the day's data ----

def _prev_close(rows: list[dict], day: str) -> Optional[float]:
    before = [r for r in rows if r["t"][:10] < day and OPEN_MIN <= bar_min(r) < CLOSE_MIN]
    return before[-1]["close"] if before else None


def _change_series(rows: list[dict], day: str) -> Optional[dict]:
    """{"prev": yesterday's close, "at": {minute the bar closed: close}} for a 5-minute series, or None."""
    prev = _prev_close(rows, day)
    today = day_bars(rows, day)
    if not prev or not today:
        return None
    return {"prev": prev, "at": {bar_min(r) + BAR_MIN: r["close"] for r in today}}


def _pct_at(series: Optional[dict], m: int) -> Optional[float]:
    if not series:
        return None
    seen = [t for t in series["at"] if t <= m]
    return (series["at"][max(seen)] - series["prev"]) / series["prev"] * 100 if seen else None


def flow_ticks(root: Path, day: str) -> dict:
    """{symbol: [(seconds after midnight, calls net - puts net), ...]} from every expiration's file that day."""
    folder = root / "flow" / day
    out: dict = {}
    for sym in FLOW_SYMBOLS:
        rows = []
        for path in sorted(folder.glob(sym + "-*.jsonl")) if folder.is_dir() else []:
            for t in flow.read_ticks(path):
                net = sum((b - s) if k[0] == "C" else -(b - s) for k, (b, s) in t["d"].items() if k[:1] in ("C", "P"))
                rows.append((flow._secs(t["t"]), net))
        if rows:
            out[sym] = sorted(rows)
    return out


def gamma_read(root: Path, day: str) -> Optional[dict]:
    """SPY's (else QQQ's) flip and regime as worked out before that day's open, or None."""
    from tracker import keylevels
    saved = read_json(root / "levels" / ("%s.json" % day)) or {}
    for sym in ("SPY", "QQQ"):
        card = saved.get(sym)
        pre = keylevels.premarket_read(card, day) if isinstance(card, dict) else None
        flip = ((pre or {}).get("v1") or {}).get("flip")
        if pre and pre.get("regime") and flip:
            return {"symbol": sym, "regime": pre["regime"], "flip": flip}
    return None


def macro_windows(day: str, evs: Optional[list] = None) -> list[dict]:
    """[{label, start, end}] minutes of that day's Fed / CPI / jobs windows."""
    out = []
    for e in events.on_day(day, evs if evs is not None else events._cached_events()):
        if e["kind"] not in MACRO_KINDS:
            continue
        h, m = (int(x) for x in e["time"].split(":"))
        at = h * 60 + m
        end = FED_UNTIL_MIN if e["kind"] == "fed" else at + MACRO_AFTER_MIN
        out.append({"label": MACRO_NAMES[e["kind"]], "kind": e["kind"], "start": at - MACRO_BEFORE_MIN, "end": end})
    return out


def calendar_from(evs: Optional[list] = None) -> Optional[str]:
    """The first day the release calendar covers: earlier days can't say whether there was a release."""
    days = [e["date"] for e in (evs if evs is not None else events._cached_events()) if e["kind"] in MACRO_KINDS]
    return min(days) if days else None


def day_data(day: str, spy: list[dict], qqq: list[dict], rows: Callable[[str], list[dict]], root: Path,
             or_minutes: int = 30, evs: Optional[list] = None) -> dict:
    """Everything the checks need for one day. rows(symbol) gives that symbol's 5-minute bars around the day;
    a symbol that can't be read counts 0 and sets "errors" (so the day isn't saved as final)."""
    errors = []

    def series(sym: str) -> Optional[dict]:
        try:
            return _change_series(rows(sym), day)
        except bars.BarsError as e:
            log.info("lean v2: %s bars for %s: %s", sym, day, e)
            errors.append(sym)
            return None
    cal = calendar_from(evs)
    return {"day": day, "spy": day_bars(spy, day), "qqq": day_bars(qqq, day), "or_minutes": or_minutes,
            "vix": series(VIX_SYMBOL), "sectors": {s: series(s) for s in SECTORS},
            "flow": flow_ticks(root, day), "gamma": gamma_read(root, day),
            "macro": macro_windows(day, evs), "calendar": bool(cal and day >= cal), "errors": errors}


def available(data: dict) -> dict:
    """Which checks had data that day (trap always does: it reads SPY and QQQ's own bars)."""
    return {"flow": bool(data["flow"]), "gamma": bool(data["gamma"]), "vix": bool(data["vix"]),
            "sectors": all(data["sectors"].values()), "macro": data["calendar"], "trap": bool(data["spy"])}


# ---- the checks at one minute ----

def flow_input(ticks: dict, m: int) -> dict:
    if not ticks:
        return _inp(0, "no flow data")
    end, start = m * 60, (m - FLOW_WINDOW_MIN) * 60
    net = {s: sum(v for t, v in rows if start < t <= end) for s, rows in ticks.items()}
    if not any(any(start < t <= end for t, _ in rows) for rows in ticks.values()):
        return _inp(0, "no flow in the last 30 min")
    total, names = sum(net.values()), " + ".join(sorted(ticks))
    value = 1 if total >= FLOW_EDGE_USD else -1 if total <= -FLOW_EDGE_USD else 0
    side = "to calls" if total >= 0 else "to puts"
    return _inp(value, "%s flow %s net %s in 30 min" % (names, _usd(total), side), usd=round(total))


def gamma_input(g: Optional[dict], price: Optional[float]) -> dict:
    if not g or price is None:
        return _inp(0, "no before-the-open gamma levels")
    above = price > g["flip"]
    where = "%s %s the flip (%.2f)" % (g["symbol"], "above" if above else "below", g["flip"])
    if above and g["regime"] == "positive":
        return _inp(1, where + ", positive gamma")
    if not above and g["regime"] == "negative":
        return _inp(-1, where + ", negative gamma")
    return _inp(0, "%s, %s gamma: mixed" % (where, g["regime"]))


def vix_input(series: Optional[dict], m: int) -> dict:
    p = _pct_at(series, m)
    if p is None:
        return _inp(0, "no VIX data")
    if p >= VIX_RISK_OFF_PCT:
        return _inp(-1, "VIX %+.0f%% today: risk-off" % p, pct=round(p, 1))
    return _inp(0, "VIX %+.1f%% today" % p, pct=round(p, 1))


def sector_input(series: dict, m: int) -> dict:
    k, p, v = (_pct_at(series.get(s), m) for s in SECTORS)
    if k is None or p is None or v is None:
        return _inp(0, "no sector data")
    spread = k - (p + v) / 2
    if spread >= SECTOR_EDGE_PCT:
        return _inp(1, "tech leads defensives by %.2f pts" % spread, spread=round(spread, 2))
    if spread <= -SECTOR_EDGE_PCT:
        return _inp(-1, "defensives lead tech by %.2f pts" % -spread, spread=round(spread, 2))
    return _inp(0, "tech and defensives even (%+.2f pts)" % spread, spread=round(spread, 2))


def macro_input(windows: list[dict], m: int, known: bool = True) -> dict:
    for w in windows:
        if w["start"] <= m <= w["end"]:
            return _inp(0, "%s window (%s to %s)" % (w["label"], hm12(w["start"]), hm12(w["end"])), active=True,
                        kind=w["kind"])
    return _inp(0, "no release window" if known else "release calendar doesn't cover this day", active=False)


def trap_at(rows: list[dict], or_minutes: int, m: int) -> Optional[dict]:
    """The latest bull or bear trap still counting at minute m, or None. A trap stops counting after
    TRAP_HOLD_MIN minutes, or sooner when price makes a new day high (bull) or low (bear) past it."""
    rng = opening_range(rows, or_minutes)
    done = [r for r in rows if bar_min(r) + BAR_MIN <= m]
    if not rng or not done:
        return None
    found, hi, lo = None, done[0]["high"], done[0]["low"]
    for k in range(1, len(done)):
        r, end = done[k], bar_min(done[k]) + BAR_MIN
        new_hi, new_lo = r["high"] > hi, r["low"] < lo
        if found and ((found["kind"] == "bull" and new_hi) or (found["kind"] == "bear" and new_lo)):
            found = None                                    # the move went on: no longer a trap
        if end > OPEN_MIN + or_minutes:
            for kind, new in (("bull", new_hi), ("bear", new_lo)):
                if not new:
                    continue
                for j in range(k + 1, min(k + 1 + TRAP_BARS, len(done))):
                    c = done[j]["close"]
                    if (c < rng["high"]) if kind == "bull" else (c > rng["low"]):
                        found = {"kind": kind, "made": end, "at": bar_min(done[j]) + BAR_MIN,
                                 "level": rng["high" if kind == "bull" else "low"]}
                        break
        hi, lo = max(hi, r["high"]), min(lo, r["low"])
    if not found or m - found["at"] >= TRAP_HOLD_MIN:
        return None
    return found


def trap_input(spy: list[dict], qqq: list[dict], or_minutes: int, m: int) -> dict:
    hits = [(s, t) for s, t in (("SPY", trap_at(spy, or_minutes, m)), ("QQQ", trap_at(qqq, or_minutes, m))) if t]
    if not hits:
        return _inp(0, "no trap")
    sym, t = max(hits, key=lambda h: h[1]["at"])
    word = "high" if t["kind"] == "bull" else "low"
    return _inp(-1 if t["kind"] == "bull" else 1, "%s %s trap: new day %s at %s, closed back %s the range %s at %s" % (
        sym, t["kind"], word, hm12(t["made"]), "under" if t["kind"] == "bull" else "over", word, hm12(t["at"])),
        kind=t["kind"])


def inputs_at(data: dict, m: int) -> dict:
    """Every check at minute m, using only bars and flow up to m."""
    spy_close = [r["close"] for r in data["spy"] if bar_min(r) + BAR_MIN <= m]
    return {"macro": macro_input(data["macro"], m, data["calendar"]),
            "trap": trap_input(data["spy"], data["qqq"], data["or_minutes"], m),
            "vix": vix_input(data["vix"], m),
            "gamma": gamma_input(data["gamma"], spy_close[-1] if spy_close else None),
            "flow": flow_input(data["flow"], m),
            "sectors": sector_input(data["sectors"], m)}


# ---- combine ----

def _label(name: str, inp: dict) -> str:
    if name == "trap":
        return "%s trap" % inp.get("kind", "bull")
    return LABEL[name]


def combine(base: dict, inputs: dict) -> dict:
    """The v2 read: the base R1-R6 lean, lowered (never flipped, never raised) by the checks that point against it.
    Returns a new dict with lowered_by (the checks that changed it, in INPUTS order) and why."""
    out = {"lean": base.get("lean"), "weight": base.get("weight"), "posture": base.get("posture"),
           "rule_id": base.get("rule_id"), "rule": base.get("rule"), "lowered_by": [], "why": None}
    macro = inputs.get("macro") or {}
    if macro.get("active"):
        changed = out["lean"] in ("calls", "puts") or out["posture"] != "sit_aside"
        return {**out, "lean": "neither" if out["lean"] else None, "weight": None, "posture": "sit_aside",
                "lowered_by": ["macro"] if changed else [], "why": macro["reason"] + ": sit aside"}
    side = out["lean"]
    if side not in ("calls", "puts"):
        return out
    against = -1 if side == "calls" else 1
    weight, lowered = out["weight"], []
    for name in INPUTS:
        inp = inputs.get(name) or {}
        if inp.get("value") != against or weight is None:
            continue
        weight = "half" if weight == "full" else None
        lowered.append(name)
    if not lowered:
        return out
    why = " and ".join(_label(n, inputs[n]) for n in lowered) + " lowered it"
    return {**out, "lean": side if weight else "neither", "weight": weight, "lowered_by": lowered, "why": why}


def word(read: Optional[dict]) -> str:
    """"Calls (half) · VIX risk-off lowered it" style text."""
    if not read or not read.get("lean"):
        return "none yet"
    w = {"calls": "Calls", "puts": "Puts", "neither": "Neither"}[read["lean"]]
    w += " (half)" if read.get("weight") == "half" else " · sit aside" if read.get("posture") == "sit_aside" else ""
    return w + (" · " + read["why"] if read.get("why") else "")


def replay(data: dict, minutes: list[int], base_at: dict) -> list[dict]:
    """[{m, read, inputs}] for each minute that has a base lean (base_at: {minute: R1-R6 lean dict})."""
    return [{"m": m, "read": combine(base_at[m], ins), "inputs": ins}
            for m in minutes if m in base_at for ins in (inputs_at(data, m),)]


# ---- live ----

def _extra_rows(sym: str, day: str, load: Callable) -> list[dict]:
    hit = _extra.get((sym, day))
    if hit and time.time() - hit[0] < EXTRA_TTL_S:
        return hit[1]
    rows = load(sym, day)
    _extra[(sym, day)] = (time.time(), rows)
    return rows


def live(lean: dict, root: Path, load: Callable = bars.intraday, verdict: Optional[str] = None,
         evs: Optional[list] = None) -> Optional[dict]:
    """The v2 block for /api/lean: the read at the latest bar, its checks, and the changes through the day.
    lean is leanline.page's payload (it carries the day, the range minutes and every bar's SPY / QQQ sides)."""
    from tracker.tradectx import lean_from_sides
    day, pts = lean.get("day"), lean.get("points") or []
    if lean.get("error") or not day or not pts:
        return None
    asked = lean.get("asked") or day               # the date the lean's own bars were asked for
    spy, qqq = (load(s, asked) for s in ("SPY", "QQQ"))   # the same bars the lean just read (its own cache)
    data = day_data(day, spy, qqq, lambda s: _extra_rows(s, asked, load), root, int(lean.get("or_minutes") or 30),
                    evs)
    from tracker.leanline import sides
    orm = data["or_minutes"]
    now_min = pts[-1]["m"]
    sa, sb = sides(data["spy"], orm, now_min), sides(data["qqq"], orm, now_min)
    base_at = {m: lean_from_sides(sa[m][1], sb[m][1]) for m in set(sa) & set(sb)}
    reads = replay(data, sorted(base_at), base_at)
    changes, last = [], None
    for r in reads:
        key = (r["read"]["lean"], r["read"]["weight"], r["read"]["posture"])
        if key != last:
            changes.append({"m": r["m"], "time": hm12(r["m"]), **r["read"], "read": word(r["read"])})
            last = key
    now = reads[-1] if reads else None
    return {"now": {**now["read"], "m": now["m"], "time": hm12(now["m"]), "word": word(now["read"])} if now else None,
            "inputs": now["inputs"] if now else None, "changes": changes, "available": available(data),
            "verdict": verdict}
