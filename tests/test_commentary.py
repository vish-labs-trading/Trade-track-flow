"""What's happening: fact hash dedupe, the three triggers, phases (incl. a 1:00 PM early close), fact citations and
the timeline cap. Fixture bars and a temp folder only; nothing under trader/."""

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import bars, commentary as cm  # noqa: E402
from tracker.clock import NY  # noqa: E402

DAY = "2026-12-18"          # a Friday
EARLY = "2026-12-24"
PREV = "2026-12-17"
RANGE = [100.0, 100.5, 100.2, 99.8, 100.4, 100.1]
NO_EVENTS: list = []


def mk(closes, day=DAY, start="09:30"):
    y, mo, d = map(int, day.split("-"))
    h, m = map(int, start.split(":"))
    return [{"t": (dt.datetime(y, mo, d, h, m, tzinfo=NY) + dt.timedelta(minutes=5 * n)).isoformat(), "date": day,
             "open": c, "high": c + 0.1, "low": c - 0.1, "close": c, "volume": 1000} for n, c in enumerate(closes)]


def up_then_down(n=78):
    """Range, a climb above it to 102 by 11:00, then a slide to 98.5 by the close."""
    climb = [100.7 + 0.1 * k for k in range(12)]
    fall = [climb[-1] - 0.12 * k for k in range(1, n - len(RANGE) - len(climb) + 1)]
    return RANGE + climb + fall


def loader(spy, day=DAY, extra=None):
    extra = extra or {}

    def load(sym, _day=None):
        if sym in ("SPY", "QQQ"):
            return mk([99.5], day=PREV if day == DAY else "2026-12-23", start="15:55") + mk(spy, day=day)
        return mk([100.0], day=PREV if day == DAY else "2026-12-23", start="15:55") + mk(extra.get(sym, [100.0] * len(spy)), day=day)
    return load


def ctx_for(spy, day=DAY, evs=NO_EVENTS, extra=None, levels=None, flow=None, tmp=None):
    root = Path(tmp)
    if levels:
        (root / "levels").mkdir(exist_ok=True)
        (root / "levels" / ("%s.json" % day)).write_text(json.dumps({"SPY": levels}))
    if flow:
        (root / "flow" / day).mkdir(parents=True, exist_ok=True)
        (root / "flow" / day / "SPY-1.jsonl").write_text("\n".join(json.dumps(t) for t in flow) + "\n")
    load = loader(spy, day, extra)
    return cm.context(day, lambda s: load(s), root, 30, evs)


def lines_of(story):
    return [(ln["at"], ln["trigger"], ln["text"]) for ln in story["lines"]]


class HashTests(unittest.TestCase):
    def test_hash_ignores_order_and_follows_ids(self):
        a = {"x:1": {"v": 1}, "y:2": {"v": 2}}
        b = {"y:2": {"v": 9}, "x:1": {"v": 0}}
        self.assertEqual(cm.fact_hash(a), cm.fact_hash(b))
        self.assertNotEqual(cm.fact_hash(a), cm.fact_hash({"x:1": {}, "y:3": {}}))

    def test_same_facts_publish_once(self):
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for([100.0] * 6 + [100.05] * 72, tmp=d)     # a flat day: nothing but phases
            story = cm.advance(cm._empty(DAY), ctx, 16 * 60)
            self.assertEqual([t for _, t, _ in lines_of(story)], ["phase_change"] * 3 + ["event"] + ["phase_change"] * 3)
            self.assertEqual(story["lines"][3]["text"], "First lean read at 10:05 AM is Neither: Both in between: no clear side.")
            again = cm.advance(story, ctx, 16 * 60)
            self.assertEqual(again, story)
            # re-reading the same step from scratch gives the same hash, so nothing new is published
            self.assertEqual(cm.fact_hash(cm.facts_at(ctx, 11 * 60)), cm.fact_hash(cm.facts_at(ctx, 11 * 60 + 5)))


class PhaseTests(unittest.TestCase):
    def test_phases_on_a_full_day(self):
        close = 16 * 60
        self.assertEqual([cm.phase_at(m, close) for m in (540, 570, 600, 720, 900, 959, 960)],
                         ["pre_open", "open", "range_set", "lunch", "power_hour", "power_hour", "closed"])
        self.assertEqual(cm.steps(close)[:3], [540, 570, 575])
        self.assertEqual(cm.steps(close)[-1], 960)

    def test_early_close_at_one_skips_power_hour(self):
        evs = [{"date": EARLY, "time": "13:00", "kind": "early_close", "label": "Early close: market shuts at 1:00 PM"}]
        self.assertEqual(cm.close_min(EARLY, evs), 13 * 60)
        self.assertEqual(cm.phase_at(12 * 60 + 59, 780), "lunch")
        self.assertEqual(cm.phase_at(13 * 60, 780), "closed")
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for([100.0] * 6 + [100.05] * 36, day=EARLY, evs=evs, tmp=d)
            story = cm.advance(cm._empty(EARLY), ctx, 13 * 60)
        got = lines_of(story)
        self.assertEqual([a for a, t, _ in got if t == "phase_change"], ["9:00 AM", "9:30 AM", "10:00 AM", "12:00 PM", "1:00 PM"])
        self.assertIn("Before the open: Early close: market shuts at 1:00 PM.", got[0][2])
        self.assertTrue(got[-1][2].startswith("Closed at 1:00 PM (early close). SPY finished up"))
        self.assertFalse(any("Power hour" in t for _, _, t in got))

    def test_range_set_line_names_the_range(self):
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, tmp=d), 10 * 60)
        self.assertEqual(story["lines"][-1]["text"], "Range set at 10:00 AM: SPY 99.90 to 100.10.")


class EventTests(unittest.TestCase):
    def test_lean_change_and_lost_flip_are_events_with_citations(self):
        lv = {"regime": "positive", "flip": 101.0, "call_wall": 101.6, "put_wall": 99.0,
              "built": DAY + "T09:00:00-05:00"}
        with tempfile.TemporaryDirectory() as d:
            ctx = ctx_for(up_then_down(), levels=lv, tmp=d)
            story = cm.advance(cm._empty(DAY), ctx, 16 * 60)
        texts = [t for _, _, t in lines_of(story)]
        joined = " ".join(texts)
        self.assertIn("First lean read at 10:05 AM is Calls: SPY and QQQ both above VWAP and their range high.", joined)
        self.assertIn("SPY is above the flip (101.00) since", joined)
        self.assertIn("SPY touched the call wall (101.60) at", joined)
        self.assertRegex(joined, r"SPY lost the flip \(101\.00\) at \d+:\d\d [AP]M: dealers now push moves further\.")
        self.assertIn("SPY touched the put wall (99.00)", joined)
        for ln in story["lines"]:
            self.assertTrue(ln["cites"])
            for fid in ln["cites"]:
                self.assertIn(fid, story["facts"])                  # every citation is a stored fact
        lost = next(ln for ln in story["lines"] if "lost the flip" in ln["text"])
        self.assertEqual(lost["trigger"], "event")
        self.assertIn("flip:below@%d" % lost["m"], lost["cites"])

    def test_a_repeated_fact_keeps_each_occurrence(self):
        lv = {"regime": "positive", "flip": 101.0, "built": DAY + "T09:00:00-05:00"}
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for(up_then_down(), levels=lv, tmp=d), 16 * 60)
        below = sorted(k for k in story["facts"] if k.startswith("flip:below@"))
        self.assertEqual(len(below), 2)                       # 9:35 (opened below) and the later loss
        for k in below:
            self.assertEqual(story["facts"][k]["at"], int(k.split("@")[1]))
        first = next(ln for ln in story["lines"] if below[0] in ln["cites"])
        self.assertIn("SPY is below the flip (101.00) at 9:35 AM", first["text"])

    def test_opening_past_a_wall_is_said_plainly(self):
        lv = {"regime": "positive", "flip": 90.0, "call_wall": 95.0, "put_wall": 85.0, "built": DAY + "T09:00:00-05:00"}
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, levels=lv, tmp=d), 10 * 60)
        self.assertIn("SPY opened above the call wall (95.00).", " ".join(t for _, _, t in lines_of(story)))

    def test_vix_jump_and_its_easing(self):
        vix = [100.0] * 20 + [112.0] * 10 + [104.0] * 48
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, extra={"^VIX": vix}, tmp=d), 16 * 60)
        texts = {t for _, _, t in lines_of(story)}
        self.assertIn("11:15 AM", {a for a, _, t in lines_of(story) if "VIX is up 12% today" in t})
        self.assertTrue(any("VIX eased back under +10% today." in t for t in texts))

    def test_macro_window_open_then_closed(self):
        evs = [{"date": DAY, "time": "14:00", "kind": "fed", "label": "Fed rate decision 2:00 PM"}]
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, evs=evs, tmp=d), 16 * 60)
        got = {a: t for a, _, t in lines_of(story)}
        self.assertEqual(got["1:55 PM"], "Fed decision window open (1:55 PM to 2:45 PM): sit aside.")
        self.assertEqual(got["2:50 PM"], "Fed decision window closed at 2:45 PM.")

    def test_biggest_flow_window(self):
        flow = [{"t": "09:41:00", "d": {"C100": [700000, 0]}}, {"t": "09:52:00", "d": {"P99": [2000000, 0]}},
                {"t": "10:20:00", "d": {"C100": [100000, 0]}}]
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, flow=flow, tmp=d), 16 * 60)
        got = [(a, t) for a, _, t in lines_of(story) if "flow" in t]
        self.assertEqual(got, [("9:45 AM", "Biggest 5-minute flow so far: SPY +$700K net to calls in the 5 minutes from 9:40 AM."),
                               ("9:55 AM", "Biggest 5-minute flow so far: SPY −$2.0M net to puts in the 5 minutes from 9:50 AM.")])

    def test_sector_leader_change(self):
        xlk = [100.0] * 30 + [100.8] * 48
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for([100.0] * 6 + [100.05] * 72, extra={"XLK": xlk}, tmp=d), 16 * 60)
        self.assertIn(("12:05 PM", "Tech took the lead over defensives at 12:05 PM."),
                      [(a, t) for a, _, t in lines_of(story)])


class CadenceTests(unittest.TestCase):
    def test_a_drift_change_alone_gives_a_cadence_line(self):
        spy = RANGE + [100.05] * 30 + [100.3] * 42     # inside the range all day: no lean change, only drift
        with tempfile.TemporaryDirectory() as d:
            story = cm.advance(cm._empty(DAY), ctx_for(spy, tmp=d), 16 * 60)
        cad = [ln for ln in story["lines"] if ln["trigger"] == "cadence" and ln["m"] > 11 * 60]
        self.assertEqual(len(cad), 1)
        self.assertEqual(cad[0]["at"], "12:35 PM")
        self.assertEqual(cad[0]["text"], "12:35 PM: SPY is up 0.3% from the open; lean Neither.")
        self.assertEqual({c.split("@")[0] for c in cad[0]["cites"]}, {"drift:+0.5", "lean1:neither:None:None"})
        self.assertTrue(all(f in story["facts"] for f in cad[0]["cites"]))

    def test_cadence_waits_after_another_line(self):
        facts = {"drift:+0.5": {"id": "drift:+0.5", "kind": "drift", "pct": 0.4, "at": 700}}
        ctx = {"close": 960}
        self.assertIsNone(cm.make_line(700, facts, {}, ctx, last_line=690))
        self.assertEqual(cm.make_line(700, facts, {}, ctx, last_line=680)["trigger"], "cadence")
        self.assertIsNone(cm.make_line(980, facts, {}, ctx, last_line=None))     # after the close: no cadence


class StoreTests(unittest.TestCase):
    def test_timeline_cap_keeps_the_newest_and_only_their_facts(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cm, "MAX_LINES", 3):
            story = cm.advance(cm._empty(DAY), ctx_for(up_then_down(), tmp=d), 16 * 60)
        self.assertEqual(len(story["lines"]), 3)
        self.assertEqual(story["lines"][-1]["trigger"], "phase_change")
        self.assertEqual(set(story["facts"]), {f for ln in story["lines"] for f in ln["cites"]})

    def test_page_saves_once_and_reports_states(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cm, "store_dir", return_value=Path(d) / "story"):
            load = loader([100.0] * 6 + [100.05] * 72)
            early = cm.page(dt.datetime(2026, 12, 18, 8, 0, tzinfo=NY), load, evs=NO_EVENTS, root=Path(d))
            self.assertEqual((early["state"], early["note"], early["latest"]), ("pre_open", "Nothing yet today.", None))
            self.assertFalse((Path(d) / "story").exists())
            mid = cm.page(dt.datetime(2026, 12, 18, 11, 0, tzinfo=NY), load, evs=NO_EVENTS, root=Path(d))
            self.assertEqual(mid["state"], "live")
            self.assertEqual(mid["latest"]["text"], "First lean read at 10:05 AM is Neither: Both in between: no clear side.")
            path = Path(d) / "story" / ("%s.json" % DAY)
            first = path.stat().st_mtime_ns
            calls = []
            cm.page(dt.datetime(2026, 12, 18, 11, 1, tzinfo=NY), lambda s, day: calls.append(s) or load(s, day),
                    evs=NO_EVENTS, root=Path(d))
            self.assertEqual((calls, path.stat().st_mtime_ns), ([], first))   # no step due: nothing read or saved
            after = cm.page(dt.datetime(2026, 12, 18, 17, 0, tzinfo=NY), load, evs=NO_EVENTS, root=Path(d))
            self.assertEqual(after["state"], "after_close")
            self.assertEqual(after["latest"]["trigger"], "phase_change")
            self.assertEqual([x["at"] for x in after["earlier"]][-1], "9:00 AM")      # newest first
            sat = cm.page(dt.datetime(2026, 12, 19, 12, 0, tzinfo=NY), load, evs=NO_EVENTS, root=Path(d))
            self.assertEqual((sat["state"], sat["note"]), ("market_closed", "Market closed today."))

    def test_bars_failure_keeps_the_saved_lines(self):
        def boom(sym, day):
            raise bars.BarsError("down")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(cm, "store_dir", return_value=Path(d)):
            out = cm.page(dt.datetime(2026, 12, 18, 11, 0, tzinfo=NY), boom, evs=NO_EVENTS, root=Path(d))
        self.assertEqual(out["error"], "Couldn't read SPY / QQQ bars right now.")
