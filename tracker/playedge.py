"""Which play features actually worked, from your own tracked plays. Pure math over trader/plays.json.

For every feature (Prime or not, conviction, flow side, market tide, time of day, day or swing, and any tags a
play carries) the plays are grouped and scored the honest way: reached +25% BEFORE the stop, reached +50% and
+100% before the stop, crossed the stop first, and the average best gain. A group needs MIN_SAMPLE plays before
its numbers mean anything; smaller groups are shown but marked thin.

This is what turns "historically higher follow-through" from a claim into your own measured number, and what the
finder's thresholds should be tuned against.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Callable, Optional

from tracker import events, plays

MIN_SAMPLE = 30       # change no rule on fewer plays than this
TRUST_SAMPLE = 100    # and only trust a difference past this many, when the ranges don't overlap
PRIOR_WEIGHT = 10     # small groups are pulled toward the overall rate as if they had 10 average plays
Z = 1.96
TIME_BUCKETS = ((9 * 60 + 45, "9:45-10:30 open drive"), (10 * 60 + 30, "10:30-11:30 morning"),
                (11 * 60 + 30, "11:30-13:30 lunch"), (13 * 60 + 30, "13:30-15:00 afternoon"), (15 * 60, "15:00+ power hour"))


def time_bucket(p: dict) -> str:
    t = dt.datetime.fromisoformat(p["alert_at"])
    m = t.hour * 60 + t.minute
    label = "before 9:45"
    for start, name in TIME_BUCKETS:
        if m >= start:
            label = name
    return label


FEATURES: dict[str, Callable[[dict], Optional[str]]] = {
    "Prime": lambda p: "Prime" if p.get("prime") else "not Prime",
    "Conviction": lambda p: "%s/5" % p["conviction"] if p.get("conviction") else None,
    "Flow side": lambda p: p.get("side"),
    "Market tide": lambda p: p.get("tide"),
    "Time of day": time_bucket,
    "Horizon": lambda p: "day (0-1 DTE)" if plays.dte(p["expiry"], dt.date.fromisoformat(p["date"])) < 2 else "swing (2+ DTE)",
    "Call or put": lambda p: p["kind"],
    "Stacked": lambda p: "3+ alerts" if len(p.get("alerts") or []) >= 3 else "2 alerts" if len(p.get("alerts") or []) == 2 else "single",
    "Source": lambda p: "found in flow" if p.get("source") == "flow" else "typed in",
}


def wilson(hits: int, n: int) -> tuple[float, float]:
    """95% range for a hit rate (Wilson score interval), in %."""
    if not n:
        return (0.0, 0.0)
    p = hits / n
    mid = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return (round(max(0.0, mid - half) * 100), round(min(1.0, mid + half) * 100))


def _score(outs: list[dict], base: Optional[float] = None) -> dict:
    n = len(outs)
    hits = [sum(1 for o in outs if o["milestones"][k]["before_stop"]) for k in range(3)]

    def rate(k: int) -> float:
        return round(hits[k] / n * 100) if n else 0
    b = rate(0) / 100 if base is None else base
    return {"n": n, "thin": n < MIN_SAMPLE, "trusted": n >= TRUST_SAMPLE, "range_25": wilson(hits[0], n),
            "shrunk_25": round((hits[0] + PRIOR_WEIGHT * b) / (n + PRIOR_WEIGHT) * 100) if n else 0,
            "clean_25": rate(0), "clean_50": rate(1), "clean_100": rate(2),
            "stop_first": round(sum(1 for o in outs if o["stop_first"]) / n * 100) if n else 0,
            "avg_peak": round(sum(o["peak_pct"] for o in outs) / n, 1) if n else 0}


def tags_of(p: dict) -> list[str]:
    """Extra labels a play carries (e.g. "negative gamma", "chop day"), from the finder's context checks."""
    return [str(t) for t in p.get("tags") or [] if isinstance(t, str)][:12]


def report(items: list[dict], stop_pct: float = plays.DEFAULT_STOP_PCT, today: Optional[dt.date] = None,
           score: Callable = plays.outcome) -> dict:
    """{"all": score, "features": [{"name", "groups": [{"value", ...score}]}], "tags": [...]}.
    Only plays with at least an hour of tracking (or finished) count, so a play posted a minute ago isn't a 'loss'."""
    today = today or dt.date.today()
    settled = [p for p in items if _settled(p, today)]
    all_outs = {p["id"]: score(p, stop_pct) for p in settled}
    # a play whose price record has a long gap before its peak may have missed the stop or the peak: shown, not scored
    done = [p for p in settled if not all_outs[p["id"]]["data_gap"]]
    outs = {p["id"]: all_outs[p["id"]] for p in done}
    overall = _score(list(outs.values()))
    base = overall["clean_25"] / 100
    features = []
    for name, fn in FEATURES.items():
        groups: dict = {}
        for p in done:
            v = fn(p)
            if v:
                groups.setdefault(v, []).append(outs[p["id"]])
        if len(groups) > 1:
            rows = [{"value": v, **_score(o, base)} for v, o in groups.items()]
            features.append({"name": name, "groups": sorted(rows, key=lambda r: -r["shrunk_25"])})
    tag_groups: dict = {}
    for p in done:
        for t in tags_of(p):
            tag_groups.setdefault(t, []).append(outs[p["id"]])
    tags = sorted(({"value": t, **_score(o, base)} for t, o in tag_groups.items()), key=lambda r: -r["n"])
    return {"all": {**overall, "otm_pct": _avg([p.get("otm_pct") for p in done])}, "features": features, "tags": tags,
            "min_sample": MIN_SAMPLE, "trust_sample": TRUST_SAMPLE,
            "data_gaps": len(settled) - len(done), "max_gap_min": plays.MAX_GAP_MIN}


def costs(records: list[dict], items: list[dict], stop_pct: float = plays.DEFAULT_STOP_PCT,
          today: Optional[dt.date] = None, score: Callable = plays.outcome) -> dict:
    """What the filters cost, and the random baseline, from shadow records (tracker/shadows.py).
    items: the plays. Only plays found in the flow on days shadows were collected are compared, so all three
    rows cover the same sessions. Each filter row: shadows that filter blocked at all, and
    the ones it alone blocked (its true cost: nothing else would have stopped them). A filter whose blocked plays
    do as well as the posted ones, past TRUST_SAMPLE, is a candidate to relax or turn into a tag."""
    from tracker import shadows
    today = today or dt.date.today()
    since = min((x["date"] for x in records), default=None)
    mine = [p for p in items if since and p.get("source") == "flow" and p["date"] >= since and _settled(p, today)]
    mine_outs = [o for o in (score(p, stop_pct) for p in mine) if not o["data_gap"]]
    posted = {**_score(mine_outs), "otm_pct": _avg([p.get("otm_pct") for p in mine])}
    done = [x for x in records if _settled(x, today)]
    outs = {x["id"]: _outcome_cached(x, stop_pct) for x in done}
    done = [x for x in done if not outs[x["id"]]["data_gap"]]
    blocked = [x for x in done if x.get("shadow")]
    rows = []
    for key, label, _ in shadows.REASONS:
        hit = [outs[x["id"]] for x in blocked if key in (x.get("reasons") or [])]
        alone = [outs[x["id"]] for x in blocked if (x.get("reasons") or []) == [key]]
        if hit:
            a = _score(alone)
            verdict = ("costs you plays" if a["trusted"] and a["range_25"][0] > posted.get("range_25", (100, 100))[1]
                       else "saves you losses" if a["trusted"] and a["range_25"][1] < posted.get("range_25", (0, 0))[0]
                       else "too early to say")
            rows.append({"key": key, "label": label, "any": _score(hit), "alone": a, "verdict": verdict,
                         "otm_pct": _avg([x.get("otm_pct") for x in blocked if (x.get("reasons") or []) == [key]])})
    base = [x for x in done if x.get("baseline")]
    return {"filters": rows, "baseline": {**_score([outs[x["id"]] for x in base]),
                                          "otm_pct": _avg([x.get("otm_pct") for x in base])},
            "posted": posted, "pick": shadows.PICK_RULE, "per_reason": shadows.PER_REASON, "collecting_since": since}


_OUTS: dict = {}
_OUTS_MAX = 50_000


def _outcome_cached(x: dict, stop_pct: float) -> dict:
    """plays.outcome for a shadow record, kept until its path grows (finished records are scored once)."""
    path = x.get("path") or []
    key = (x["id"], x.get("date"), len(path), path[-1][0] if path else None, stop_pct)
    hit = _OUTS.get(key)
    if hit is None:
        if len(_OUTS) > _OUTS_MAX:
            _OUTS.clear()
        hit = _OUTS[key] = plays.outcome(x, stop_pct)
    return hit


def _avg(xs: list) -> Optional[float]:
    xs = [float(x) for x in xs if isinstance(x, (int, float))]
    return round(sum(xs) / len(xs), 2) if xs else None


def _settled(p: dict, today: dt.date) -> bool:
    if p.get("status") != "open" or p["date"] < today.isoformat():
        return True      # most plays: no need to walk the path
    path = events.tradable_points(p.get("path") or [])
    tracked_s = (path[-1][0] - p["alert_ts"]) if path else 0
    return tracked_s >= 3600
