"""plays.outcome, remembered between page loads. The Plays page scores each play about 13 times (the list, the hit
rates, the edge report, every stop in the sensitivity table) and asks again every 15 seconds, though only the open
plays have a new price.

A remembered score is only used when everything plays.outcome reads is the same, by content and not by id or length:
    the play      entry, alert_ts and every point of the path (a digest of all of them)
    the question  the stop and the milestones
    the calendar  the holidays and early closes that decide which points count (built in plus trader/events.json)
It reads nothing else: not the clock, not the expiry, not the status. Anything the digest can't read exactly is
scored the plain way. Scores of plays no longer in the list are dropped, so memory follows the plays file.
Remembered scores are shared between pages and threads: read them, never change them.
"""

from __future__ import annotations

import hashlib
import threading
from array import array
from typing import Optional

from tracker import events, plays

MAX_QUESTIONS = 16                             # stop + milestones pairs kept per play (a page asks 6)
SESSION_KINDS = ("holiday", "early_close")     # the only events events.session_bounds looks at

_lock = threading.Lock()
_kept: dict = {}      # calendar -> {play digest -> {(stop, milestones) -> outcome}}; only the latest calendar


def digest(p: dict) -> Optional[bytes]:
    """Every number plays.outcome reads from the play, exactly; None when one isn't a plain [time, price] number."""
    try:
        points = [v for t, px in p.get("path") or [] for v in (t, px)]
        return hashlib.blake2b(array("d", [p["entry"], p["alert_ts"], *points]).tobytes(), digest_size=16).digest()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


class Scores:
    """One page's scorer: call it like plays.outcome, with plays from the list it was made with."""

    def __init__(self, items: list[dict]):
        self._events = events.current()
        calendar = tuple((e["date"], e["kind"]) for e in self._events if e["kind"] in SESSION_KINDS)
        self._items = items                    # held, so an id() below can't be reused by another play
        self._digests = {id(p): digest(p) for p in items}
        with _lock:
            old = _kept.get(calendar) or {}
            self._scores = {d: old.get(d) or {} for d in self._digests.values() if d}
            _kept.clear()
            _kept[calendar] = self._scores

    def __call__(self, p: dict, stop_pct: float = plays.DEFAULT_STOP_PCT, milestones: tuple = plays.MILESTONES) -> dict:
        scores = self._scores.get(self._digests.get(id(p)))
        if scores is None:
            return plays.outcome(p, stop_pct, milestones, self._events)
        question = (repr(stop_pct), repr(milestones))     # repr: 25 and 25.0 are equal but print differently
        hit = scores.get(question)
        if hit is None:
            hit = plays.outcome(p, stop_pct, milestones, self._events)
            with _lock:
                if len(scores) >= MAX_QUESTIONS:
                    scores.clear()
                scores[question] = hit
        return hit
