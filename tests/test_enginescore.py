"""Engine scorecard: slot reads, +30/+60 scoring, baselines, gamma regime, recorded badges and verdicts."""

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import enginescore as es, playedge  # noqa: E402
from tracker.clock import NY  # noqa: E402

DAY = "2026-12-18"


def mk(closes, day=DAY, start="09:30", vol=1000):
    """5-minute bars with high/low 0.1 around each close."""
    y, mo, d = map(int, day.split("-"))
    h, m = map(int, start.split(":"))
    out = []
    for n, c in enumerate(closes):
        t = dt.datetime(y, mo, d, h, m, tzinfo=NY) + dt.timedelta(minutes=5 * n)
        out.append({"t": t.isoformat(), "date": day, "open": c, "high": c + 0.1, "low": c - 0.1, "close": c,
                    "volume": vol})
    return out


RANGE = [100.0, 100.5, 100.2, 99.8, 100.4, 100.1]     # 9:30-9:55: range 99.7-100.6, 10:00 close 100.1


def trend_day(step=0.2):
    """Range, then a steady climb above the range high for the rest of the day (78 bars)."""
    return RANGE + [100.7 + step * k for k in range(72)]


class SlotTests(unittest.TestCase):
    def test_slots_are_thirty_minutes_apart(self):
        self.assertEqual(es.SLOTS[0], 10 * 60)
        self.assertEqual(es.SLOTS[-1], 15 * 60 + 30)
        self.assertEqual({b - a for a, b in zip(es.SLOTS, es.SLOTS[1:])}, {30})

    def test_judge(self):
        self.assertEqual(es.judge("calls", 0.2), "right")
        self.assertEqual(es.judge("calls", -0.2), "wrong")
        self.assertEqual(es.judge("puts", -0.2), "right")
        self.assertEqual(es.judge("puts", 0.03), "flat")
        self.assertIsNone(es.judge("calls", None))
        self.assertIsNone(es.judge("neither", 0.5))


class LeanDayTests(unittest.TestCase):
    def test_trend_day_every_read_right(self):
        spy, qqq = mk(trend_day()), mk(trend_day())
        day = es.lean_day(spy, qqq, DAY)
        reads = day["lean_or30"]
        self.assertEqual(len(reads), len(es.SLOTS))
        self.assertEqual(reads[0]["at"], "10:00")
        self.assertEqual(reads[0]["claim"], "neither")     # the 9:55 bar is still inside the 30-minute range
        first = reads[1]
        self.assertEqual(first["claim"], "calls")
        self.assertEqual(first["m30"], "right")
        self.assertEqual(first["m60"], "right")
        # the last slot has a +30 bar (the 15:55 bar closes at 16:00) but no +60 bar: unscored, never "wrong"
        self.assertEqual(reads[-1]["m30"], "right")
        self.assertIsNone(reads[-1]["m60"])

    def test_inside_range_is_no_read(self):
        flat = mk(RANGE + [100.2] * 72)
        reads = es.lean_day(flat, flat, DAY)["lean_or30"]
        self.assertTrue(all(r["claim"] == "neither" for r in reads))
        self.assertTrue(all(r["m30"] is None for r in reads))

    def test_baseline_is_side_of_first_30_minutes(self):
        up = mk([99.0] + RANGE[1:] + [100.7] * 72)     # 9:30 open 99.0, 10:00 close 100.1: up
        reads = es.lean_day(up, up, DAY)["open30"]
        self.assertTrue(all(r["claim"] == "calls" for r in reads))

    def test_or15_variant_reads_earlier_range(self):
        spy = mk(trend_day())
        day = es.lean_day(spy, spy, DAY)
        self.assertIn("lean_or15", day)
        self.assertEqual(len(day["lean_or15"]), len(es.SLOTS))

    def test_early_close_slots_unscored(self):
        short = mk(trend_day()[:42])          # bars to 12:55 only
        reads = es.lean_day(short, short, DAY)["lean_or30"]
        at = {r["at"]: r for r in reads}
        self.assertEqual(at["12:30"]["m30"], "right")     # the 12:55 bar closes at 13:00: still scored
        self.assertTrue(all(r["m30"] is None for r in reads if r["at"] >= "13:00"))

    def test_reversal_scores_wrong(self):
        up_then_down = RANGE + [100.8] * 6 + [99.0] * 66   # calls at 10:30, then a drop before 11:00
        spy = mk(up_then_down)
        reads = {r["at"]: r for r in es.lean_day(spy, spy, DAY)["lean_or30"]}
        self.assertEqual(reads["10:30"]["claim"], "calls")
        self.assertEqual(reads["10:30"]["m30"], "wrong")


class ScoreTests(unittest.TestCase):
    def test_tally_and_wilson_match_playedge(self):
        reads = [{"claim": "calls", "m30": "right", "m60": "right"}] * 6 + \
                [{"claim": "puts", "m30": "wrong", "m60": None}] * 3 + \
                [{"claim": "calls", "m30": "flat", "m60": "flat"}] + [{"claim": "neither", "m30": None, "m60": None}]
        t = es.tally(reads, "m30")
        self.assertEqual((t["right"], t["wrong"], t["flat"], t["no_read"]), (6, 3, 1, 1))
        self.assertEqual(t["scored"], 9)
        self.assertAlmostEqual(t["rate"], 66.7, places=1)
        self.assertEqual(tuple(t["range"]), playedge.wilson(6, 9))
        self.assertIsNone(es.tally([], "m30")["rate"])

    def test_verdict_thresholds(self):
        good = {"scored": 400, "range": [60, 70]}
        base = {"scored": 400, "range": [45, 55]}
        self.assertEqual(es.verdict(good, base, sessions=19), "collecting")
        self.assertEqual(es.verdict({**good, "scored": 99}, base, sessions=30), "collecting")
        self.assertEqual(es.verdict(good, base, sessions=20), "helps")
        self.assertEqual(es.verdict(base, good, sessions=20), "worse")
        self.assertEqual(es.verdict({"scored": 400, "range": [50, 60]}, base, sessions=20), "no_better")
        self.assertEqual(es.verdict(good, None, sessions=20), "no_baseline")


class GammaTests(unittest.TestCase):
    def daily(self, ranges):
        """Daily rows ending on DAY, each with a range of r% of a 100 open."""
        start = dt.date(2026, 12, 18) - dt.timedelta(days=len(ranges) - 1)
        return [{"date": (start + dt.timedelta(days=k)).isoformat(), "open": 100.0, "high": 100 + r, "low": 100.0,
                 "close": 100.0} for k, r in enumerate(ranges)]

    def test_positive_gamma_right_on_quiet_day(self):
        r = es.gamma_read(self.daily([1, 1, 1, 1, 1, 0.5]), DAY, "positive")
        self.assertEqual(r["claim"], "smaller")
        self.assertEqual(r["result"], "right")

    def test_negative_gamma_wrong_on_quiet_day(self):
        self.assertEqual(es.gamma_read(self.daily([1, 1, 1, 1, 1, 0.5]), DAY, "negative")["result"], "wrong")

    def test_baseline_follows_yesterday(self):
        r = es.gamma_read(self.daily([1, 1, 1, 1, 1, 2, 3]), DAY, "positive")   # yesterday 2 > avg 1: says larger
        self.assertEqual(r["base_claim"], "larger")
        self.assertEqual(r["base_result"], "right")

    def test_not_enough_history(self):
        self.assertIsNone(es.gamma_read(self.daily([1, 1, 0.5]), DAY, "positive"))
        self.assertIsNone(es.gamma_read(self.daily([1] * 7), DAY, None))


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.object(es, "store_dir", return_value=Path(self.tmp.name))
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_one_record_per_symbol_tag_and_slot(self):
        now = dt.datetime(2026, 12, 18, 10, 41, tzinfo=NY)
        tags = [{"tag": "ROOM TIGHT"}, {"tag": "STRETCHED"}, {"tag": "COUNTER-TREND"}]
        walls = {"call_wall": 101.0, "put_wall": 98.0}
        for k in range(3):
            es.record_badges("NVDA", "call", 100.0, 99.0, walls, tags, now + dt.timedelta(minutes=k))
        lines = (Path(self.tmp.name) / ("reads-%s.jsonl" % DAY)).read_text().splitlines()
        got = sorted(json.loads(x)["engine"] for x in lines)
        self.assertEqual(got, ["room_tight", "stretched"])
        es.record_badges("NVDA", "call", 100.0, 99.0, walls, tags, now + dt.timedelta(minutes=30))
        self.assertEqual(len((Path(self.tmp.name) / ("reads-%s.jsonl" % DAY)).read_text().splitlines()), 4)

    def test_room_tight_scored_by_wall(self):
        rec = {"engine": "room_tight", "symbol": "NVDA", "m": 10 * 60 + 30, "kind": "call", "wall": 101.0,
               "spot": 100.0}
        held = mk(RANGE + [100.5] * 72, day=DAY)
        broke = mk(RANGE + [100.5] * 6 + [101.5] * 66, day=DAY)
        self.assertEqual(es.score_record(rec, held), "right")
        self.assertEqual(es.score_record(rec, broke), "wrong")
        self.assertIsNone(es.score_record({**rec, "m": 15 * 60 + 30}, held))

    def test_stretched_scored_by_return_toward_prev_close(self):
        rec = {"engine": "stretched", "symbol": "NVDA", "m": 10 * 60 + 30, "spot": 100.6, "prev_close": 95.0}
        back = mk(RANGE + [100.6] * 6 + [99.5] * 66)
        on = mk(RANGE + [100.6] * 6 + [102.0] * 66)
        self.assertEqual(es.score_record(rec, back), "right")
        self.assertEqual(es.score_record(rec, on), "wrong")


class StoreTests(unittest.TestCase):
    def test_completed_days_saved_and_reused(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            spy = mk(trend_day())
            calls = []

            def load(sym, day):
                calls.append(sym)
                return spy
            now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
            first = es.lean_history(now, load, days=[DAY])
            self.assertTrue((Path(d) / ("%s.json" % DAY)).exists())
            n = len(calls)
            again = es.lean_history(now, load, days=[DAY])
            self.assertEqual(len(calls), n)          # read from the store, no new bar loads
            self.assertEqual(first, again)

    def test_today_not_saved_while_open(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            now = dt.datetime(2026, 12, 18, 11, 0, tzinfo=NY)
            es.lean_history(now, lambda s, day: mk(trend_day()), days=[DAY])
            self.assertFalse((Path(d) / ("%s.json" % DAY)).exists())


class HalfDayTests(unittest.TestCase):
    HALF = "2026-12-24"   # 1:00 PM early close

    def test_saved_half_day_is_rebuilt_once_without_the_after_close_bar(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            path = Path(d) / ("%s.json" % self.HALF)
            path.write_text(json.dumps({"rules_version": es.RULES_VERSION, "open30": [], "old": True}))
            now = dt.datetime(2026, 12, 28, 9, 0, tzinfo=NY)
            out = es.lean_history(now, lambda s, day: mk(trend_day(), day=self.HALF), days=[self.HALF])
            saved = json.loads(path.read_text())
            self.assertTrue(saved.get("early_cut"))
            self.assertNotIn("old", saved)
            self.assertTrue(out[self.HALF].get("early_cut"))

    def test_half_day_kept_when_bars_are_gone(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            path = Path(d) / ("%s.json" % self.HALF)
            path.write_text(json.dumps({"rules_version": es.RULES_VERSION, "open30": [], "old": True}))

            def gone(sym, day):
                raise es.bars.BarsError("no bars")
            now = dt.datetime(2026, 12, 28, 9, 0, tzinfo=NY)
            out = es.lean_history(now, gone, days=[self.HALF])
            self.assertTrue(out[self.HALF].get("old"))
            self.assertTrue(json.loads(path.read_text()).get("old"))


class ReportTests(unittest.TestCase):
    def test_report_shape(self):
        days = {DAY: es.lean_day(mk(trend_day()), mk(trend_day()), DAY)}
        rep = es.report(days, gamma=[], records=[])
        names = [e["engine"] for e in rep["engines"]]
        self.assertEqual(names[:2], ["lean_or30", "lean_or15"])
        lean = rep["engines"][0]
        self.assertEqual(lean["sessions"], 1)
        self.assertEqual(lean["verdict"], "collecting")
        self.assertEqual(lean["m30"]["right"], len(es.SLOTS) - 1)
        self.assertEqual(lean["main"], lean["m30"])
        self.assertIn("baseline", lean)
        self.assertEqual(lean["days"]["ahead"] + lean["days"]["behind"] + lean["days"]["tied"], 1)
        self.assertEqual(rep["min_sessions"], es.MIN_SESSIONS)


class MatchedBaselineTests(unittest.TestCase):
    def test_baseline_scored_only_where_the_lean_called(self):
        e = [{"claim": "neither", "m30": None}, {"claim": "calls", "m30": "right"}, {"claim": "calls", "m30": None}]
        b = [{"claim": "puts", "m30": "wrong"}, {"claim": "puts", "m30": "wrong"}, {"claim": "puts", "m30": "right"}]
        self.assertEqual(es.matched(e, b, "m30"), [b[1]])

    def test_day_with_no_lean_read_is_not_even(self):
        flat = mk(RANGE + [100.2] * 72)
        rep = es.report({DAY: es.lean_day(flat, flat, DAY)}, gamma=[], records=[])
        self.assertEqual(rep["engines"][0]["days"], {"ahead": 0, "behind": 0, "tied": 0, "no_read": 1})
        self.assertEqual(rep["engines"][0]["baseline"]["main"]["scored"], 0)


class VersionTests(unittest.TestCase):
    def test_old_rule_file_is_rebuilt(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            (Path(d) / ("%s.json" % DAY)).write_text(json.dumps({"lean_or30": [], "open30": []}))
            now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
            out = es.lean_history(now, lambda s, day: mk(trend_day()), days=[DAY])
            self.assertEqual(out[DAY]["rules_version"], es.RULES_VERSION)
            self.assertEqual(json.loads((Path(d) / ("%s.json" % DAY)).read_text())["rules_version"], es.RULES_VERSION)


class RecordedTests(unittest.TestCase):
    def test_final_result_is_kept_after_the_bars_are_gone(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es, "store_dir", return_value=Path(d)):
            rec = {"engine": "room_tight", "symbol": "NVDA", "day": DAY, "slot": 630, "m": 630, "kind": "call",
                   "wall": 101.0, "spot": 100.0}
            (Path(d) / ("reads-%s.jsonl" % DAY)).write_text(json.dumps(rec) + "\n")
            now = dt.datetime(2026, 12, 21, 9, 0, tzinfo=NY)
            first = es.recorded(now, lambda s, day: mk(RANGE + [100.5] * 72))
            self.assertEqual(first[0]["result"], "right")
            later = es.recorded(now, lambda s, day: [])         # bars no longer available
            self.assertEqual(later[0]["result"], "right")


class GammaHistoryTests(unittest.TestCase):
    def test_today_waits_for_tomorrow(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es.skills, "TRADER", Path(d)):
            (Path(d) / "levels").mkdir()
            for day in ("2026-12-17", DAY):
                (Path(d) / "levels" / ("%s.json" % day)).write_text(json.dumps(
                    {"SPY": {"regime": "positive", "built": day + "T09:01:00-05:00"}}))
            rows = []
            for k in range(11):
                day = (dt.date(2026, 12, 8) + dt.timedelta(days=k)).isoformat()
                rows += mk(RANGE + [100.2] * 72, day=day)
            now = dt.datetime(2026, 12, 18, 17, 0, tzinfo=NY)
            got = es.gamma_history(now, lambda sym, day: rows)
            self.assertEqual([g["day"] for g in got], ["2026-12-17"])
            self.assertTrue((Path(d) / "engines" / "gamma-2026-12-17.json").exists())
            again = es.gamma_history(now, lambda sym, day: [])     # bars gone: the saved result stays
            self.assertEqual(again, got)

    def test_a_card_built_after_the_open_is_not_scored_but_its_morning_regime_is(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(es.skills, "TRADER", Path(d)):
            (Path(d) / "levels").mkdir()
            late = {"SPY": {"regime": "negative", "built": "2026-12-17T14:05:00-05:00"},
                    "QQQ": {"regime": "negative", "built": "2026-12-17T14:05:00-05:00",
                            "premarket": {"regime": "positive", "built": "2026-12-17T09:01:00-05:00"}}}
            (Path(d) / "levels" / "2026-12-17.json").write_text(json.dumps(late))
            rows = []
            for k in range(11):
                rows += mk(RANGE + [100.2] * 72, day=(dt.date(2026, 12, 8) + dt.timedelta(days=k)).isoformat())
            got = es.gamma_history(dt.datetime(2026, 12, 18, 17, 0, tzinfo=NY), lambda sym, day: rows)
            self.assertEqual([(g["symbol"], g["regime"]) for g in got], [("QQQ", "positive")])

    def test_daily_from_5m_skips_thin_days(self):
        rows = mk(RANGE + [100.2] * 72) + mk([100.0] * 5, day="2026-12-19")
        d = es.daily_from_5m(rows)
        self.assertEqual([r["date"] for r in d], [DAY])
        self.assertEqual((d[0]["open"], d[0]["high"]), (100.0, 100.6))


class RouteTests(unittest.TestCase):
    def test_engine_scores_route(self):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        from tracker import server
        with mock.patch.object(es, "page", return_value={"engines": [], "ok": True}):
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
                c.request("GET", "/api/engine-scores", headers={"Host": "127.0.0.1"})
                r = c.getresponse()
                body = json.loads(r.read())
                c.close()
            finally:
                httpd.shutdown()
                httpd.server_close()
        self.assertEqual(r.status, 200)
        self.assertTrue(body["ok"])


if __name__ == "__main__":
    unittest.main()
