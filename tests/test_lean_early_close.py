"""The lean stops at the real close: on a 1:00 PM early close the 1:00-1:05 bar is not a session bar."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import leanline  # noqa: E402


def bars(day, hhmm_list):
    return [{"t": "%sT%s:00-05:00" % (day, hm), "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1} for hm in hhmm_list]


class EarlyCloseTests(unittest.TestCase):
    TIMES = ["09:25", "09:30", "12:55", "13:00", "13:05", "15:55", "16:00"]

    def test_half_day_ends_at_one(self):
        got = [r["t"][11:16] for r in leanline.day_bars(bars("2026-12-24", self.TIMES), "2026-12-24")]
        self.assertEqual(got, ["09:30", "12:55"])

    def test_day_after_thanksgiving_2026_is_a_half_day(self):
        got = [r["t"][11:16] for r in leanline.day_bars(bars("2026-11-27", self.TIMES), "2026-11-27")]
        self.assertEqual(got, ["09:30", "12:55"])

    def test_normal_day_ends_at_four(self):
        got = [r["t"][11:16] for r in leanline.day_bars(bars("2026-12-23", self.TIMES), "2026-12-23")]
        self.assertEqual(got, ["09:30", "12:55", "13:00", "13:05", "15:55"])


if __name__ == "__main__":
    unittest.main()
