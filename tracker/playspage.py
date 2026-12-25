"""What the Plays tab shows: the list (today, earlier swings still open, finished), counts, honest hit rates,
and the full read-out of one play. Read-only."""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Callable, Optional

from tracker import clock, events, flow, habits, playedge, pacecues, playbadges, playplan, playreads, pctfmt, plays, playscan, playscores, playstats, shadows

SORTS = ("newest", "peak", "now")

log = logging.getLogger("tracker.plays")


def row(p: dict, o: dict, today: dt.date, now: Optional[dt.datetime] = None, th: Optional[dict] = None) -> dict:
    base = _row(p, o, today)
    quote = playbadges.quote_state(p, o, now or dt.datetime.combine(today, dt.time(16, 30), plays.NY))
    return {**base, "quote_state": quote, "badges": playbadges.for_play(base, quote, playbadges.cue_for(o, th), today)}


def _row(p: dict, o: dict, today: dt.date) -> dict:
    return {"id": p["id"], "label": plays.label(p), "symbol": p["symbol"], "kind": p["kind"], "strike": p["strike"],
            "expiry": p["expiry"], "date": p["date"], "time": p["alert_at"][11:16], "prime": bool(p.get("prime")),
            "style": plays.style(p["expiry"], dt.date.fromisoformat(p["date"])), "dte_now": plays.dte(p["expiry"], today),
            "alerts": len(p.get("alerts") or []), "source": p.get("source"), "status": p.get("status"),
            "side": p.get("side"), "conviction": p.get("conviction"), "tide": p.get("tide"), "stack": p.get("stack"),
            "tags": p.get("tags") or [], "risk": p.get("risk") or "full",
            "entry": o["entry"], "peak_pct": o["peak_pct"], "now": o["now"], "now_pct": o["now_pct"],
            "best": o["best_milestone"], "stop_first": o["stop_first"], "spark": o["spark"]}


def _sorted(rows: list[dict], sort: str) -> list[dict]:
    if sort == "peak":
        return sorted(rows, key=lambda r: -r["peak_pct"])
    if sort == "now":
        return sorted(rows, key=lambda r: -r["now_pct"])
    return sorted(rows, key=lambda r: (r["date"], r["time"]), reverse=True)


COSTS_TTL_S = 300
_COSTS: dict = {}


def _costs(items: list[dict], stop: float, today: dt.date, score: Callable = plays.outcome) -> dict:
    """The filter-cost table re-scores every kept shadow record: worked out at most every COSTS_TTL_S."""
    key, hit = (today.isoformat(), stop), _COSTS.get("v")
    if hit and hit[0] == key and time.monotonic() - hit[1] < COSTS_TTL_S:
        return hit[2]
    out = playedge.costs(shadows.recent(today), items, stop, today, score)
    _COSTS["v"] = (key, time.monotonic(), out)
    return out


def page(now: dt.datetime, sort: str = "newest", pick: Optional[str] = None, path=None) -> dict:
    if sort not in SORTS:
        raise plays.PlayError("bad sort")
    cfg = playscan.cfg()
    stop = float(cfg.get("options_stop_loss_pct") or plays.DEFAULT_STOP_PCT)
    today = now.date()
    items = plays.tidy(plays.load(path or plays.FILE), today)
    score = playscores.Scores(items)
    outs = {p["id"]: score(p, stop) for p in items}
    th = pacecues.settings(cfg)
    rows = {p["id"]: row(p, outs[p["id"]], today, now, th) for p in items}
    todays = [rows[p["id"]] for p in items if p["date"] == today.isoformat()]
    earlier = [rows[p["id"]] for p in items if p["date"] < today.isoformat() and plays.alive(p, today)]
    done = [rows[p["id"]] for p in items if p["date"] < today.isoformat() and not plays.alive(p, today)]
    week_start = (today - dt.timedelta(days=today.weekday())).isoformat()
    edge = playedge.report(items, stop, today, score)
    target = float(cfg.get("options_take_profit_pct") or playstats.DEFAULT_TARGET_PCT)
    edge = {**edge, "costs": _costs(items, stop, today, score),
            "stats": playstats.report(items, stop, target, today, score)}
    out = {"date": today.isoformat(), "sort": sort, "stop_pct": stop,
           "today": _sorted(todays, sort), "earlier": _sorted(earlier, sort), "finished": _sorted(done, sort)[:60],
           "stats": {"today": plays.stats([p for p in items if p["date"] == today.isoformat()], stop, score),
                     "week": plays.stats([p for p in items if p["date"] >= week_start], stop, score),
                     "all": plays.stats(items, stop, score)},
           "settings": {"min_premium": cfg.get("plays_min_premium_usd") or playscan.NOTABLE_USD,
                        "gate": cfg.get("plays_gate") or "all"},
           "scan": playscan.log_summary(today.isoformat()),
           "edge": edge,
           "flow_tickers": [i["symbol"] for i in flow.poll_list(lambda: flow.board_for(today.isoformat()), flow.config())[0]],
           "record": plays.record_gaps(items, now)}
    chosen = next((p for p in items if p["id"] == pick), None)
    if chosen:
        finished = [p for p in items if not plays.alive(p, today)]
        out["detail"] = detail(chosen, outs[chosen["id"]], cfg, now, finished, score)
    return out


def playback(p: dict, o: dict) -> list[dict]:
    """Entry, low before peak, milestones, peak and now, in time order with minutes since the alert."""
    start = dt.datetime.fromisoformat(p["alert_at"])

    def at(hhmm: Optional[str]) -> Optional[int]:
        if not hhmm:
            return None
        h, m = (int(x) for x in hhmm.split(":"))
        return max(0, h * 60 + m - (start.hour * 60 + start.minute))
    ev = [{"kind": "entry", "text": "Entry %s" % _usd(o["entry"]), "at": start.strftime("%H:%M"), "after": 0}]
    if o["low_at"]:
        ev.append({"kind": "low", "text": "Low before peak %s (%s)" % (pctfmt.label(o["low_pct"]), _usd(o["low"])), "at": o["low_at"]})
    ev += [{"kind": "stone", "text": "+%d%% reached (%s)%s" % (s["pct"], _usd(s["price"]), "" if s["before_stop"] else " after the stop"),
            "at": s["at"]} for s in o["milestones"] if s["reached"]]
    if o["stop_at"]:
        ev.append({"kind": "stop", "text": "Stop crossed (%s)" % _usd(o["stop_px"]), "at": o["stop_at"]})
    if o["peak_pct"] > 0:
        ev.append({"kind": "peak", "text": "Peak %s (%s)" % (pctfmt.label(o["peak_pct"]), _usd(o["peak"])), "at": o["peak_at"]})
    ev.append({"kind": "now", "text": "Now %s" % pctfmt.label(o["now_pct"]), "at": o["now_at"]})
    multi_day = p["date"] != dt.datetime.fromtimestamp((events.tradable_points(p.get("path") or []) or [[p["alert_ts"]]])[-1][0], plays.NY).date().isoformat()
    for e in ev:
        e.setdefault("after", None if multi_day else at(e["at"]))
    return sorted(ev, key=lambda e: (e["after"] if e["after"] is not None else 0, ["entry", "low", "stop", "stone", "peak", "now"].index(e["kind"])))


def _usd(x: float) -> str:
    return "$%.2f" % x if x >= 1 else "$%.4f" % x


def levels(p: dict, now: dt.datetime) -> dict:
    """Stock levels for today's plays: opening range, VWAP, high/low, and what would prove the idea wrong."""
    if p["date"] != now.date().isoformat():
        return {"note": "Stock levels are shown on the day of the alert only."}
    rows = playreads.session(p["symbol"])
    if not rows:
        return {"note": "Couldn't read %s's bars from Yahoo right now." % p["symbol"]}
    rng, vw = playreads.opening_range(rows), playreads.vwap(rows)
    up = p["kind"] == "call"
    wrong = []
    if rng:
        wrong.append("a 5-minute close %s the opening-range %s ($%.2f)" % ("under" if up else "over", "low" if up else "high",
                                                                          rng["low"] if up else rng["high"]))
    if vw:
        wrong.append("the stock losing VWAP ($%.2f)" % vw if up else "the stock reclaiming VWAP ($%.2f)" % vw)
    return {"price": rows[-1]["close"], "or_high": rng and rng["high"], "or_low": rng and rng["low"], "vwap": vw,
            "day_high": max(r["high"] for r in rows), "day_low": min(r["low"] for r in rows),
            "invalidation": "The idea is wrong on " + " or ".join(wrong) + "." if wrong else None}


def flow_read(p: dict) -> dict:
    """This contract's premium and the ticker's call/put totals on the alert day, if you track its flow."""
    folder = flow.FLOW_DIR / p["date"]
    path = folder / ("%s-%d.jsonl" % (p["symbol"], plays.expiry_ts(p["expiry"])))
    ticks = flow.read_ticks(path)
    if not ticks:
        polled = flow.poll_list(lambda: flow.board_for(clock.now_ny().date().isoformat()), flow.config())[0]
        return {"tracked": p["symbol"] in {i["symbol"] for i in polled}, "empty": True}
    key = flow.key(p["kind"], p["strike"])
    mine = [t["d"][key] for t in ticks if key in t["d"]]
    v = flow.view(ticks, 0, 5)
    return {"tracked": True, "empty": False, "contract_buy": sum(b for b, _ in mine), "contract_sell": sum(s for _, s in mine),
            "calls": v["totals"]["call"], "puts": v["totals"]["put"], "updated": v["updated"]}


def swing_plan(p: dict) -> Optional[list[str]]:
    """A common scale-out plan for swing plays, for comparison (your own exits are in Risk & sizing)."""
    if plays.dte(p["expiry"], dt.date.fromisoformat(p["date"])) < 2:
        return None
    e = float(p["entry"])
    return ["Sell 40%% at +50%% ($%.2f), then 30%% at +100%% ($%.2f), keep the last 30%%" % (e * 1.5, e * 2),
            "Stop: -50%% ($%.2f) checked at the close; after the first sale, the stop moves to the entry" % (e * 0.5),
            "Flat by 3:00 PM ET on expiration day (%s)" % p["expiry"]]


def detail(p: dict, o: dict, cfg: dict, now: dt.datetime, finished: list[dict],
           score: Callable = plays.outcome) -> dict:
    cap = habits.risk_cap(cfg, option=True)
    if cap and p.get("risk") == "half":   # VIX spike or chop day: half the usual loss cap
        cap = cap / 2
    live = plays.alive(p, now.date())
    return {"id": p["id"], "entry": p["entry"], "alert_iso": p["alert_at"][:16], "label": plays.label(p), "symbol": p["symbol"], "kind": p["kind"], "strike": p["strike"],
            "expiry": p["expiry"], "contract": p["contract"], "date": p["date"], "alert_at": p["alert_at"][11:16],
            "status": "final" if playbadges.quote_state(p, o, now) == "final" else "open" if live else p.get("status"), "source": p.get("source"), "alerts": p.get("alerts") or [],
            "prime": bool(p.get("prime")), "style": plays.style(p["expiry"], dt.date.fromisoformat(p["date"])),
            "outcome": o, "momentum": plays.momentum(o, pacecues.settings(cfg)), "follow": plays.follow_through(finished, float(cfg.get("options_stop_loss_pct") or 15), score),
            "playback": playback(p, o), "thesis": p.get("thesis"), "context": p.get("context"), "reads": p.get("reads") or {},
            "trigger": p.get("trigger"), "spot": p.get("spot"), "quote": p.get("quote"),
            "side": p.get("side"), "flags": p.get("flags") or {}, "score": p.get("score"), "conviction": p.get("conviction"),
            "tide": p.get("tide"), "lean": p.get("lean"), "prime_checks": p.get("prime_checks") or {},
            "stack": p.get("stack"), "contracts": p.get("contracts") or [], "swing_plan": swing_plan(p),
            "tags": p.get("tags") or [], "risk": p.get("risk") or "full", "filters": p.get("filters") or {},
            "path": [[t, px] for t, px in events.tradable_points(p.get("path") or [])],
            "levels": levels(p, now), "sizing": plays.sizing(o["now"], cfg, cap) if live else None, "flow": flow_read(p),
            **plan_parts(p, o, now, live)}


def plan_parts(p: dict, o: dict, now: dt.datetime, live: bool) -> dict:
    """The trade-plan pieces (playplan): alert premium, spread-and-chase check, invalidation, Support /
    Counterpoint with evidence times, best bid beside best trade."""
    prem = p.get("premium") or {}
    inv = None
    if p.get("invalidation") and p["date"] == now.date().isoformat():
        rows = playreads.done(playreads.session(p["symbol"]), now.timestamp())
        inv = playplan.invalidation_state(p["invalidation"], p["kind"], rows, p["alert_at"][11:16],
                                          rows[-1]["close"] if rows else None)
    elif p.get("invalidation"):
        inv = {**p["invalidation"], "state": None, "crossed_at": None, "away": None}
    return {"alert_premium": (prem.get("buy") or 0) + (prem.get("sell") or 0) or None,
            "spread": playplan.spread_check(p.get("quote"), float(p["entry"]), live and events.tradable(now)),
            "alert_quote": p.get("alert_quote"), "invalidation": inv,
            "evidence": playplan.support_lines(p.get("evidence"), p["kind"]),
            "best": playplan.best_line(p.get("best")),
            "lean_now": lean_now(p, now) if live else None}


def lean_since(kind: str, at_alert: Optional[str], now_lean: Optional[str], since: Optional[str]) -> Optional[dict]:
    """The market lean now against or with the play, beside what it was at the alert. Pure."""
    want = "calls" if kind == "call" else "puts"
    if now_lean not in ("calls", "puts", "neither"):
        return None
    was = "with" if at_alert == want else "against" if at_alert in ("calls", "puts") else "neutral"
    cur = "with" if now_lean == want else "against" if now_lean in ("calls", "puts") else "neutral"
    if cur == was:
        return None
    words = {"with": "with this play", "against": "against this play", "neutral": "neutral"}
    return {"now": cur, "text": "Market lean now %s (%s since %s); at the alert it was %s."
            % (words[cur], now_lean, since or "?", words[was]), "tone": "bad" if cur == "against" else "good" if cur == "with" else ""}


def lean_now(p: dict, now: dt.datetime) -> Optional[dict]:
    from tracker import leanline
    if p["date"] != now.date().isoformat():
        return None
    try:
        lean = leanline.page(int(playscan.cfg().get("or_minutes") or 30), now)
    except Exception as e:  # noqa: BLE001 - the note is extra
        log.info("plays: lean now: %r", e)
        return None
    cur = (lean or {}).get("now") if not (lean or {}).get("error") and lean.get("live") else None
    return lean_since(p["kind"], p.get("lean"), cur and cur.get("lean"), cur and cur.get("time")) if cur else None
