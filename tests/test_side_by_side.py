"""The brief and the sector strip read prices a few at a time: same answer, sooner, never more than 4 at once."""

import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import bars, liveapi, monitor, netguard, premarket  # noqa: E402

SYMS = ["AA", "BB", "CC", "DD", "EE", "FF", "GG", "HH", "JJ", "KK"]


class Reads:
    """A made-up slow provider that counts how many reads are running."""

    def __init__(self, delay=0.02):
        self.delay, self.lock, self.now, self.peak, self.calls = delay, threading.Lock(), 0, 0, []

    def __call__(self, sym):
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
            self.calls.append(sym)
        time.sleep(self.delay)
        with self.lock:
            self.now -= 1
        return sym.lower()


class SideBySideTests(unittest.TestCase):
    def setUp(self):
        liveapi._context.clear()
        self.addCleanup(liveapi._context.clear)

    def test_each_symbol_read_once_and_at_most_four_at_a_time(self):
        r = Reads()
        self.assertEqual(liveapi._side_by_side(r, SYMS), {s: s.lower() for s in SYMS})
        self.assertEqual((sorted(r.calls), r.peak), (SYMS, 4))
        self.assertEqual(liveapi._side_by_side(r, []), {})

    def test_two_pages_at_once_share_the_same_four(self):
        r = Reads()
        pages = [threading.Thread(target=liveapi._side_by_side, args=(r, SYMS)) for _ in range(3)]
        [t.start() for t in pages]
        [t.join() for t in pages]
        self.assertEqual((r.peak, len(r.calls)), (4, 30))

    def test_a_surprise_error_reaches_the_caller_and_frees_the_slots(self):
        def bad(sym):
            raise KeyError(sym)
        for _ in range(3):
            with self.assertRaises(KeyError):
                liveapi._side_by_side(bad, SYMS)
        self.assertEqual(len(liveapi._side_by_side(Reads(0), SYMS)), 10)

    def test_brief_keeps_biggest_gap_first_and_board_order_for_ties(self):
        gaps = {"BB": 3.0, "CC": -5.0}
        with mock.patch.object(monitor, "board_symbols", return_value=[(s, "watch") for s in SYMS]), \
                mock.patch.object(monitor, "positions", return_value={}), \
                mock.patch.object(premarket, "for_symbol", side_effect=lambda s, *_: {"gap_pct": gaps.get(s, 0)}), \
                mock.patch.object(liveapi, "_yesterday", side_effect=lambda s, _: None if s == "AA" else {"close": 1}):
            b = liveapi.brief_page({})
        self.assertEqual([x["symbol"] for x in b["stocks"]], ["CC", "BB", "AA"] + SYMS[3:])
        self.assertIsNone(b["stocks"][2]["yesterday"])   # one stock's miss leaves the others in place

    def test_sectors_skip_the_ones_that_failed(self):
        def daily(sym):
            if sym == "XLK":
                raise bars.BarsError("no answer")
            return [{"close": 100.0}, {"close": 101.0 if sym == "XLE" else 100.0}]
        with mock.patch.object(bars, "live_daily", side_effect=daily):
            out = liveapi.sectors_page()
        self.assertEqual((out["spy"], out["sectors"][0]["symbol"], len(out["sectors"])), (0.0, "XLE", len(liveapi.SECTORS) - 1))

    def test_reads_refused_together_back_off_once(self):
        together = threading.Barrier(4)

        def refuse(*_, **__):
            together.wait(5)
            raise urllib.error.HTTPError("u", 503, "busy", {}, None)

        def read(sym):
            with self.assertRaises(bars.BarsError):
                bars._fetch(sym, "5d", "1d")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(netguard, "STATE", Path(d) / "n.json"), \
                mock.patch.object(bars.safeurl, "urlopen", side_effect=refuse):
            liveapi._side_by_side(read, SYMS[:4])
            left = netguard.status()["seconds_left"]
        self.assertTrue(0 < left <= netguard.FIRST_WAIT_S, left)


if __name__ == "__main__":
    unittest.main()
