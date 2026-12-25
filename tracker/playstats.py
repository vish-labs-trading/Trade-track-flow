"""The plain numbers behind the hit rates, kept apart by horizon (a same-day play and a 2-week swing are never
pooled). For each group:

    target first   reached your take-profit (+30% by default) BEFORE your stop: the rule you trade by
    low before peak for plays that reached +25%, how far they fell first: 0 to -10, -10 to -20, -20 to -30,
                   -30 to -50, -50% or worse (most "winners" fall a long way first)
    time to peak   for the same plays: 0-5 min, 5-15, 15-30, 30-60, 1-2 h, 2 h+
    held to peak   swings only: the peak came the same day (D+0), the next (D+1), 2-3, 4-7 or 8+ days later

And a stop-sensitivity table: the same plays re-scored with stops of 10, 15, 20, 30 and 50%, counting how many
reached +25 / +50 / +100% before that stop. It answers "is my stop too tight?" from your own plays.
Same rules as the edge report: settled plays only, plays with a price gap left out. Information only.
"""

from __future__ import annotations

import datetime as dt
from typing import Callable, Optional

from tracker import playedge, plays, tape

LOW_BUCKETS = ((-10, "0 to -10%"), (-20, "-10 to -20%"), (-30, "-20 to -30%"), (-50, "-30 to -50%"),
               (None, "-50% or worse"))
PEAK_BUCKETS = ((5, "0-5 min"), (15, "5-15 min"), (30, "15-30 min"), (60, "30-60 min"), (120, "1-2 h"), (None, "2 h+"))
HOLD_BUCKETS = ((0, "D+0"), (1, "D+1"), (3, "2-3 days"), (7, "4-7 days"), (None, "8+ days"))
STOPS = (10, 15, 20, 30, 50)
DEFAULT_TARGET_PCT = 30.0


def horizon(p: dict) -> str:
    return "day" if plays.dte(p["expiry"], dt.date.fromisoformat(p["date"])) < 2 else "swing"


def bucket(value: float, edges: tuple, below: bool = False) -> str:
    """The label of the first edge the value fits under (or, below=True, at or above, for falling values)."""
    for edge, label in edges:
        if edge is None or (value > edge if below else value <= edge):
            return label
    return edges[-1][1]


def _count(values: list, edges: tuple, below: bool = False) -> list[dict]:
    names = [label for _, label in edges]
    counts = {n: 0 for n in names}
    for v in values:
        counts[bucket(v, edges, below)] += 1
    return [{"label": n, "n": counts[n]} for n in names]


def _peak_day(p: dict, o: dict) -> int:
    """Calendar days from the alert to the peak."""
    return (dt.datetime.fromtimestamp(o["peak_ts"], plays.NY).date() - dt.date.fromisoformat(p["date"])).days


def group(items: list[dict], outs: dict, stop: float, target: float, score: Callable = plays.outcome) -> dict:
    n = len(items)
    winners = [p for p in items if outs[p["id"]]["milestones"][0]["reached"]]
    tgt = [score(p, stop, (target,))["milestones"][0]["before_stop"] for p in items]
    out = {"n": n, "target_first": sum(tgt), "target_first_pct": round(sum(tgt) / n * 100) if n else None,
           "reached_25": len(winners),
           "low_before_peak": _count([outs[p["id"]]["low_pct"] for p in winners], LOW_BUCKETS, below=True),
           "time_to_peak": _count([outs[p["id"]]["to_peak_min"] for p in winners], PEAK_BUCKETS)}
    if items and horizon(items[0]) == "swing":
        days = [_peak_day(p, outs[p["id"]]) for p in winners]
        out = {**out, "held_to_peak": _count(days, HOLD_BUCKETS)}
    return out


def sensitivity(items: list[dict], score: Callable = plays.outcome) -> list[dict]:
    """[{stop, n, hits: [+25, +50, +100 before that stop]}]."""
    rows = []
    for s in STOPS:
        outs = [score(p, float(s)) for p in items]
        rows.append({"stop": s, "n": len(items),
                     "hits": [sum(1 for o in outs if o["milestones"][k]["before_stop"]) for k in range(3)]})
    return rows


def _paused_prime(p: dict) -> bool:
    """Passed every Prime check but was posted while Prime was paused (chop, macro window, VIX 25+)."""
    checks = p.get("prime_checks") or {}
    return bool(p.get("prime_paused")) and bool(checks) and all(checks.values())


CUTS: dict[str, Callable[[dict], bool]] = {
    "All": lambda p: True,
    "Calls": lambda p: p["kind"] == "call",
    "Puts": lambda p: p["kind"] == "put",
    "Prime": lambda p: bool(p.get("prime")),
    "Not Prime": lambda p: not p.get("prime") and not _paused_prime(p),
    "Prime paused": lambda p: _paused_prime(p),
    "Index": lambda p: tape.is_index(p["symbol"]),
    "Single names": lambda p: not tape.is_index(p["symbol"]),
}


def report(items: list[dict], stop: float = plays.DEFAULT_STOP_PCT, target: float = DEFAULT_TARGET_PCT,
           today: Optional[dt.date] = None, score: Callable = plays.outcome) -> dict:
    today = today or dt.date.today()
    settled = [p for p in items if playedge._settled(p, today)]
    outs = {p["id"]: score(p, stop) for p in settled}
    done = [p for p in settled if not outs[p["id"]]["data_gap"]]
    still_open = sum(1 for p in items if p.get("status") == "open")
    horizons = []
    for h, label in (("day", "Same-day (0-1 DTE)"), ("swing", "Swings (2+ DTE)")):
        mine = [p for p in done if horizon(p) == h]
        if not mine:
            continue
        cuts = [{"cut": name, **group([p for p in mine if fn(p)], outs, stop, target, score)}
                for name, fn in CUTS.items() if any(fn(p) for p in mine)]
        horizons.append({"key": h, "label": label, "cuts": cuts, "stops": sensitivity(mine, score)})
    return {"horizons": horizons, "stop_pct": stop, "target_pct": target, "measured": len(done), "total": len(items),
            "gaps": len(settled) - len(done), "not_settled": len(items) - len(settled), "in_progress": still_open > 0,
            "open": still_open, "low_buckets": [b for _, b in LOW_BUCKETS], "peak_buckets": [b for _, b in PEAK_BUCKETS]}
