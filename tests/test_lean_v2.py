"""Lean v2: the checks only lower the lean (never flip or raise it), macro windows, traps, each check's reason,
missing data counting 0, and its own engine on the scorecard. Fixture bars only; nothing under trader/."""

import datetime as dt
import itertools
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import bars, enginescore as es, leanv2  # noqa: E402
from tracker.clock import NY  # noqa: E402
from tracker.tradectx import RULES, lean_from_sides  # noqa: E402

DAY = "2026-12-18"
PREV = "2026-12-17"
NO_EVENTS: list = []
FED = [{"date": DAY, "time": "14:00", "kind": "fed", "label": "Fed rate decision 2:00 PM (press conference 2:30)"},
       {"date": DAY, "time": "08:30", "kind": "cpi", "label": "CPI inflation report 8:30 AM"}]


def mk(closes, day=DAY, start="09:30", spread=0.1):
    y, mo, d = map(int, day.split("-"))
    h, m = map(int, start.split(":"))
    out = []
    for n, c in enumerate(closes):
        t = dt.datetime(y, mo, d, h, m, tzinfo=NY) + dt.timedelta(minutes=5 * n)
        out.append({"t": t.isoformat(), "date": day, "open": c, "high": c + spread, "low": c - spread, "close": c,
                    "volume": 1000})
    return out


RANGE = [100.0, 100.5, 100.2, 99.8, 100.4, 100.1]


def trend_day(step=0.2):
    return RANGE + [100.7 + step * k for k in range(72)]


def with_prev(rows, prev_close):
    """The day's rows with one bar of the day before (for yesterday's close)."""
    return mk([prev_close], day=PREV, start="15:55") + rows


def base(rid):
    lean, weight, posture, rule = RULES[rid]
    return {"lean": lean, "weight": weight, "posture": posture, "rule_id": rid, "rule": rule}


def inputs(**values):
    out = {n: {"value": 0, "reason": "x"} for n in leanv2.INPUTS}
    out["macro"] = {"value": 0, "reason": "no release window", "active": False}
    for k, v in values.items():
        out[k] = {**out[k], "value": v, **({"kind": "bull" if v < 0 else "bear"} if k == "trap" else {})}
    return out


STEP = {"full": 2, "half": 1, None: 0}


class CombineTests(unittest.TestCase):
    def test_checks_never_flip_or_raise_for_any_rule_and_any_mix(self):
        names = [n for n in leanv2.INPUTS if n != "macro"]
        for rid in RULES:
            b = base(rid)
            for vals in itertools.product((-1, 0, 1), repeat=len(names)):
                r = leanv2.combine(b, inputs(**dict(zip(names, vals))))
                if b["lean"] in ("calls", "puts"):
                    self.assertIn(r["lean"], (b["lean"], "neither"))
                else:
                    self.assertEqual(r["lean"], b["lean"])
                    self.assertEqual(r["lowered_by"], [])
                self.assertLessEqual(STEP[r["weight"]], STEP[b["weight"]])
                self.assertEqual(r["rule_id"], rid)

    def test_one_check_against_lowers_one_step_and_is_named(self):
        r = leanv2.combine(base("R1"), inputs(vix=-1))
        self.assertEqual((r["lean"], r["weight"]), ("calls", "half"))
        self.assertEqual(r["lowered_by"], ["vix"])
        self.assertEqual(r["why"], "VIX risk-off lowered it")
        self.assertEqual(leanv2.word(r), "Calls (half) · VIX risk-off lowered it")

    def test_two_against_go_to_neither_and_agreeing_checks_do_nothing(self):
        r = leanv2.combine(base("R1"), inputs(vix=-1, sectors=-1, flow=1, gamma=1))
        self.assertEqual((r["lean"], r["weight"]), ("neither", None))
        self.assertEqual(r["lowered_by"], ["vix", "sectors"])
        self.assertEqual(leanv2.combine(base("R1"), inputs(flow=1, gamma=1, sectors=1))["weight"], "full")

    def test_puts_are_lowered_by_checks_pointing_up(self):
        r = leanv2.combine(base("R4"), inputs(trap=1))
        self.assertEqual((r["lean"], r["weight"]), ("neither", None))
        self.assertEqual(r["why"], "bear trap lowered it")
        self.assertEqual(leanv2.combine(base("R3"), inputs(trap=-1, vix=-1))["weight"], "full")

    def test_combine_does_not_change_its_inputs(self):
        b, ins = base("R1"), inputs(vix=-1)
        before = (json.dumps(b), json.dumps(ins))
        leanv2.combine(b, ins)
        self.assertEqual((json.dumps(b), json.dumps(ins)), before)


class MacroTests(unittest.TestCase):
    def test_windows_fed_until_245_and_cpi_before_the_open(self):
        w = {x["kind"]: x for x in leanv2.macro_windows(DAY, FED)}
        self.assertEqual((w["fed"]["start"], w["fed"]["end"]), (13 * 60 + 55, 14 * 60 + 45))
        self.assertEqual((w["cpi"]["start"], w["cpi"]["end"]), (8 * 60 + 25, 8 * 60 + 45))
        self.assertEqual(leanv2.macro_windows(DAY, NO_EVENTS), [])

    def test_sit_aside_inside_the_window_only(self):
        wins = leanv2.macro_windows(DAY, FED)
        for m, inside in ((13 * 60 + 50, False), (13 * 60 + 55, True), (14 * 60 + 45, True), (14 * 60 + 50, False)):
            inp = leanv2.macro_input(wins, m)
            self.assertEqual(inp["active"], inside, m)
            r = leanv2.combine(base("R1"), {**inputs(), "macro": inp})
            if inside:
                self.assertEqual((r["lean"], r["posture"], r["lowered_by"]), ("neither", "sit_aside", ["macro"]))
                self.assertIn("Fed decision window (1:55 PM to 2:45 PM): sit aside", r["why"])
            else:
                self.assertEqual(r["lean"], "calls")

    def test_calendar_gap_is_said(self):
        self.assertIn("doesn't cover", leanv2.macro_input([], 600, known=False)["reason"])
        self.assertEqual(leanv2.calendar_from(FED), DAY)


class TrapTests(unittest.TestCase):
    def test_bull_trap_new_high_then_close_back_under_the_range_high(self):
        # range high 100.6; 10:00-10:05 bar runs to a new high (101.1), the next closes back at 100.3
        rows = mk(RANGE + [101.0, 100.3, 100.2, 100.2, 100.2, 100.2, 100.2, 100.2, 100.2])
        t = leanv2.trap_at(rows, 30, 10 * 60 + 15)
        self.assertEqual((t["kind"], t["made"], t["at"]), ("bull", 10 * 60 + 5, 10 * 60 + 10))
        inp = leanv2.trap_input(rows, rows, 30, 10 * 60 + 15)
        self.assertEqual(inp["value"], -1)
        self.assertIn("bull trap: new day high at 10:05 AM, closed back under the range high at 10:10 AM", inp["reason"])
        self.assertIsNone(leanv2.trap_at(rows, 30, 10 * 60 + 5))            # not confirmed yet
        self.assertIsNone(leanv2.trap_at(rows, 30, 10 * 60 + 40))           # held 30 minutes only

    def test_close_back_too_late_is_no_trap(self):
        rows = mk(RANGE + [101.0, 100.9, 100.8, 100.3, 100.3])
        self.assertIsNone(leanv2.trap_at(rows, 30, 10 * 60 + 25))

    def test_bear_trap_mirror(self):
        rows = mk(RANGE + [99.2, 99.9, 100.0, 100.0])
        inp = leanv2.trap_input(rows, mk(RANGE + [100.1] * 4), 30, 10 * 60 + 15)
        self.assertEqual((inp["value"], inp["kind"]), (1, "bear"))

    def test_a_new_high_after_the_trap_ends_it(self):
        rows = mk(RANGE + [101.0, 100.3, 101.5, 101.6])
        self.assertIsNone(leanv2.trap_at(rows, 30, 10 * 60 + 20))

    def test_trend_day_has_no_trap(self):
        self.assertEqual(leanv2.trap_input(mk(trend_day()), mk(trend_day()), 30, 12 * 60)["value"], 0)


class InputReasonTests(unittest.TestCase):
    def test_flow(self):
        self.assertEqual(leanv2.flow_input({}, 600), {"value": 0, "reason": "no flow data"})
        ticks = {"QQQ": [(9 * 3600 + 50 * 60, 800_000), (9 * 3600 + 55 * 60, 700_000), (9 * 3600 + 5 * 60, -9e6)]}
        inp = leanv2.flow_input(ticks, 10 * 60)
        self.assertEqual(inp["value"], 1)
        self.assertEqual(inp["reason"], "QQQ flow +$1.5M net to calls in 30 min")
        self.assertEqual(leanv2.flow_input(ticks, 15 * 60)["reason"], "no flow in the last 30 min")
        neg = leanv2.flow_input({"SPY": [(36000, -1_200_000)], "QQQ": [(36000, 100_000)]}, 600)
        self.assertEqual((neg["value"], neg["reason"]), (-1, "QQQ + SPY flow −$1.1M net to puts in 30 min"))

    def test_flow_files_are_read_from_every_expiration(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d) / "flow" / DAY
            folder.mkdir(parents=True)
            (folder / "QQQ-1.jsonl").write_text(json.dumps({"t": "09:40:00", "d": {"C500": [900, 100], "P490": [50, 450]}}) + "\n")
            (folder / "QQQ-2.jsonl").write_text(json.dumps({"t": "09:41:00", "d": {"C501": [10, 0]}}) + "\nnot json\n")
            (folder / "QQQ-1.last.json").write_text("{}")
            self.assertEqual(leanv2.flow_ticks(Path(d), DAY), {"QQQ": [(34800, 1200), (34860, 10)]})
            self.assertEqual(leanv2.flow_ticks(Path(d), "2026-12-01"), {})

    def test_gamma(self):
        g = {"symbol": "SPY", "regime": "positive", "flip": 100.0}
        self.assertEqual(leanv2.gamma_input(g, 101)["value"], 1)
        self.assertIn("SPY above the flip (100.00), positive gamma", leanv2.gamma_input(g, 101)["reason"])
        self.assertEqual(leanv2.gamma_input(g, 99)["value"], 0)
        self.assertEqual(leanv2.gamma_input({**g, "regime": "negative"}, 99)["value"], -1)
        self.assertEqual(leanv2.gamma_input(None, 99), {"value": 0, "reason": "no before-the-open gamma levels"})

    def test_gamma_uses_only_the_premarket_card(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "levels").mkdir()
            late = {"SPY": {"regime": "positive", "flip": 100.0, "built": DAY + "T14:05:00-05:00"}}
            (Path(d) / "levels" / ("%s.json" % DAY)).write_text(json.dumps(late))
            self.assertIsNone(leanv2.gamma_read(Path(d), DAY))
            early = {"SPY": {"regime": "negative", "flip": 101.0, "built": DAY + "T09:00:00-05:00"}}
            (Path(d) / "levels" / ("%s.json" % DAY)).write_text(json.dumps(early))
            self.assertEqual(leanv2.gamma_read(Path(d), DAY), {"symbol": "SPY", "regime": "negative", "flip": 101.0})

    def test_vix_one_sided(self):
        s = {"prev": 20.0, "at": {600: 22.4, 630: 21.0}}
        self.assertEqual(leanv2.vix_input(s, 600)["value"], -1)
        self.assertEqual(leanv2.vix_input(s, 600)["reason"], "VIX +12% today: risk-off")
        self.assertEqual(leanv2.vix_input(s, 640)["value"], 0)
        self.assertEqual(leanv2.vix_input({"prev": 20.0, "at": {600: 16.0}}, 600)["value"], 0)
        self.assertEqual(leanv2.vix_input(None, 600)["reason"], "no VIX data")

    def test_sectors(self):
        up = {"XLK": {"prev": 100, "at": {600: 101}}, "XLP": {"prev": 100, "at": {600: 100.2}},
              "XLV": {"prev": 100, "at": {600: 100}}}
        self.assertEqual(leanv2.sector_input(up, 600)["value"], 1)
        self.assertIn("tech leads defensives by 0.90 pts", leanv2.sector_input(up, 600)["reason"])
        down = {**up, "XLK": {"prev": 100, "at": {600: 99.5}}}
        self.assertEqual(leanv2.sector_input(down, 600)["value"], -1)
        self.assertEqual(leanv2.sector_input({**up, "XLV": None}, 600)["reason"], "no sector data")


def loader(extra=None, fail=()):
    """5-minute rows per symbol: SPY / QQQ a trend day, the rest flat, each with yesterday's close."""
    extra = extra or {}

    def load(sym, day):
        if sym in fail:
            raise bars.BarsError("down")
        if sym in ("SPY", "QQQ"):
            return with_prev(mk(trend_day()), 99.0)
        closes = extra.get(sym, [100.0] * 78)
        return with_prev(mk(closes), 100.0)
    return load


class DayTests(unittest.TestCase):
    def test_missing_data_counts_zero_and_marks_the_day_unfinished(self):
        with tempfile.TemporaryDirectory() as d:
            load = loader(fail=("^VIX",))
            data = leanv2.day_data(DAY, load("SPY", DAY), load("QQQ", DAY), lambda s: load(s, DAY), Path(d), 30, NO_EVENTS)
            self.assertEqual(data["errors"], ["^VIX"])
            ins = leanv2.inputs_at(data, 11 * 60)
            self.assertEqual({n: ins[n]["value"] for n in leanv2.INPUTS}, {n: 0 for n in leanv2.INPUTS})
            self.assertEqual(ins["vix"]["reason"], "no VIX data")
            self.assertEqual(ins["flow"]["reason"], "no flow data")
            self.assertEqual(ins["gamma"]["reason"], "no before-the-open gamma levels")
            self.assertEqual(leanv2.available(data), {"flow": False, "gamma": False, "vix": False, "sectors": True,
                                                      "macro": False, "trap": True})

    def test_vix_jump_lowers_a_trend_day_lean_to_half(self):
        with tempfile.TemporaryDirectory() as d:
            load = loader({"^VIX": [100.0] * 20 + [112.0] * 58})
            data = leanv2.day_data(DAY, load("SPY", DAY), load("QQQ", DAY), lambda s: load(s, DAY), Path(d), 30, NO_EVENTS)
            r = leanv2.combine(lean_from_sides("up", "up"), leanv2.inputs_at(data, 12 * 60))
            self.assertEqual((r["lean"], r["weight"], r["lowered_by"]), ("calls", "half", ["vix"]))
            early = leanv2.combine(lean_from_sides("up", "up"), leanv2.inputs_at(data, 10 * 60 + 30))
            self.assertEqual(early["weight"], "full")        # the jump came after 11:10: no look-ahead


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "engines"
        self.patch = mock.patch.object(es, "store_dir", return_value=self.store)
        self.patch.start()
        self.ev = mock.patch.object(leanv2.events, "_cached_events", return_value=FED)
        self.ev.start()

    def tearDown(self):
        self.ev.stop()
        self.patch.stop()
        self.tmp.cleanup()

    def test_scored_as_its_own_engine_beside_the_lean(self):
        now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
        days = es.lean_history(now, loader({"^VIX": [100.0] * 20 + [112.0] * 58}), days=[DAY])
        d = days[DAY]
        self.assertEqual(d["v2_version"], leanv2.V2_VERSION)
        v1 = {r["at"]: r for r in d["lean_or30"]}
        for r in d["lean_v2"]:
            if r["at"] in ("14:00", "14:30"):                 # inside the Fed window: sit aside, no read
                self.assertEqual(r["claim"], "neither")
            elif r["claim"] != "neither":
                self.assertEqual(r["claim"], v1[r["at"]]["claim"])
        self.assertTrue(any(r.get("lowered_by") == ["vix"] for r in d["lean_v2"]))
        rep = es.report(days, [], [])
        eng = {e["engine"]: e for e in rep["engines"]}
        self.assertIn("lean_v2", eng)
        self.assertEqual(eng["lean_v2"]["verdict"], "collecting")
        self.assertEqual(eng["lean_v2"]["inputs_available"]["macro"], 1)
        self.assertEqual(eng["lean_v2"]["inputs_available"]["flow"], 0)
        self.assertEqual(eng["lean_v2"]["lowered"]["macro"], 2)
        self.assertNotEqual(eng["lean_v2"]["main"], eng["lean_or30"]["main"])
        self.assertEqual(eng["lean_or30"]["main"], es._lean_engine("lean_or30", {DAY: es.lean_day(
            with_prev(mk(trend_day()), 99), with_prev(mk(trend_day()), 99), DAY)})["main"])

    def test_saved_day_gets_v2_added_without_touching_v1(self):
        now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
        old = {**es.lean_day(mk(trend_day()), mk(trend_day()), DAY), "rules_version": es.RULES_VERSION,
               "lean_or30": [{"at": "10:00", "claim": "calls", "m30": "right", "m60": "right", "marker": 1}]}
        self.store.mkdir(parents=True)
        (self.store / ("%s.json" % DAY)).write_text(json.dumps(old))
        days = es.lean_history(now, loader(), days=[DAY])
        self.assertEqual(days[DAY]["lean_or30"], old["lean_or30"])
        self.assertIn("lean_v2", days[DAY])
        saved = json.loads((self.store / ("%s.json" % DAY)).read_text())
        self.assertEqual(saved["v2_version"], leanv2.V2_VERSION)
        self.assertEqual(saved["lean_or30"], old["lean_or30"])

    def test_a_failed_check_is_not_saved_as_final(self):
        now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
        es.lean_history(now, loader(fail=("XLK",)), days=[DAY])
        saved = json.loads((self.store / ("%s.json" % DAY)).read_text())
        self.assertIn("lean_v2", saved)
        self.assertNotIn("v2_version", saved)             # worked out again on the next run

    def test_days_without_v2_are_not_counted_as_v2_sessions(self):
        days = {DAY: es.lean_day(mk(trend_day()), mk(trend_day()), DAY)}
        eng = {e["engine"]: e for e in es.report(days, [], [])["engines"]}
        self.assertEqual(eng["lean_v2"]["sessions"], 0)
        self.assertEqual(eng["lean_or30"]["sessions"], 1)


class LiveTests(unittest.TestCase):
    def test_live_block_rides_on_the_lean_payload(self):
        from tracker import leanline
        load = loader({"^VIX": [100.0] * 20 + [112.0] * 58})
        now = dt.datetime(2026, 12, 18, 12, 0, tzinfo=NY)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(leanline, "_cache", {}), \
                mock.patch.object(leanv2.events, "all_events", return_value=[]):
            lean = leanline.page(30, now, load=load)
            leanv2._extra.clear()
            v2 = leanv2.live(lean, Path(d), load=load, verdict="collecting", evs=NO_EVENTS)
        self.assertEqual(v2["verdict"], "collecting")
        self.assertEqual((v2["now"]["lean"], v2["now"]["weight"]), ("calls", "half"))
        self.assertEqual(v2["now"]["word"], "Calls (half) · VIX risk-off lowered it")
        self.assertEqual(v2["inputs"]["vix"]["value"], -1)
        self.assertEqual([c["weight"] for c in v2["changes"]], ["full", "half"])
        self.assertIsNone(leanv2.live({"error": "x"}, Path("."), load=load))


class VerdictTests(unittest.TestCase):
    def test_cached_verdict_reads_the_scorecard_and_warms_in_the_background(self):
        import time
        card = {"engines": [{"engine": "lean_v2", "verdict": "collecting"}]}
        with mock.patch.object(es, "_cache", {"v": (time.time(), card)}), mock.patch.object(es, "page") as page:
            self.assertEqual(es.cached_verdict("lean_v2"), "collecting")
            page.assert_not_called()
        done = __import__("threading").Event()
        with mock.patch.object(es, "_cache", {}), mock.patch.object(es, "page", side_effect=lambda: done.set()):
            self.assertIsNone(es.cached_verdict("lean_v2"))      # nothing yet: "scoring" while it is worked out
            self.assertTrue(done.wait(2))
