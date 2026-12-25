"""News shows the last good copy at once, says how old it is, and reads a newer one in the background."""

import datetime as dt
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import newsfeed, server  # noqa: E402
from tracker.skills import read_json, write_json  # noqa: E402

HOUR = 3600
NOW = dt.datetime(2026, 11, 3, 9, 40, tzinfo=newsfeed.NY)


def copy(built, title="old story"):
    return {"built": built.isoformat(), "hours": 72, "tickers": [{"symbol": "AMD", "source": "watch"}],
            "items": [{"id": "a", "title": title, "time": (built - dt.timedelta(hours=1)).isoformat(), "tickers": ["AMD"]},
                      {"id": "b", "title": "too old", "time": (NOW - dt.timedelta(hours=73)).isoformat(), "tickers": ["AMD"]}],
            "moves": [{"ticker": "AMD", "pct": 4.2, "moving": True}],
            "earnings": [{"symbol": "AMD", "date": "2026-11-02T16:00:00-05:00", "days": 0, "soon": True},
                         {"symbol": "AMD", "date": "2026-11-04T16:00:00-05:00", "days": 2, "soon": True}], "notes": []}


class SavedCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gate, self.runs, self.result = threading.Event(), [], None
        self.addCleanup(self.gate.set)
        for p in (mock.patch.object(newsfeed, "CACHE", Path(self.tmp.name) / "news.json"),
                  mock.patch.object(newsfeed, "tickers", return_value=[{"symbol": "AMD", "source": "watch"}]),
                  mock.patch.object(server.clock, "now_ny", return_value=NOW),
                  mock.patch.object(server, "NEWS_REFRESH", server.NewsRefresh()),
                  mock.patch.object(server, "run_quick", side_effect=self.read)):
            p.start()
            self.addCleanup(p.stop)

    def read(self, args, now, timeout=None):
        """The background read: waits for the gate, then saves `result` (None = it never answered)."""
        self.runs.append(args)
        self.gate.wait(10)
        if self.result:
            write_json(newsfeed.CACHE, {"at": time.time(), "data": self.result})
        return ""

    def save(self, age_s, **extra):
        write_json(newsfeed.CACHE, {"at": time.time() - age_s, "data": copy(NOW - dt.timedelta(seconds=age_s)), **extra})

    def done(self):
        self.gate.set()
        server.NEWS_REFRESH.wait(10)

    def test_an_old_copy_shows_at_once_marked_and_without_its_prices(self):
        self.save(17 * HOUR)   # yesterday 4:40 PM, read before today's open
        d = server.news_page()
        self.assertTrue(d["saved"] and d["refreshing"])
        self.assertEqual(d["built"][:16], "2026-11-02T16:40")
        self.assertEqual(d["moves"], [])   # yesterday's move never shows as today's
        self.assertEqual([i["title"] for i in d["items"]], ["old story"])
        self.assertEqual([(e["date"][:10], e["days"]) for e in d["earnings"]], [("2026-11-04", 1)])
        self.result = copy(NOW, "new story")
        self.done()
        d = server.news_page()
        self.assertEqual((d["items"][0]["title"], d.get("saved"), d["refreshing"], len(d["moves"])), ("new story", None, False, 1))

    def test_many_pages_start_one_read(self):
        self.save(HOUR)
        for _ in range(20):
            self.assertTrue(server.news_page()["refreshing"])
        server.news_page(refresh=True)
        time.sleep(0.05)
        self.assertEqual(self.runs, [["news-page", "--refresh"]])

    def test_a_read_that_never_answers_keeps_the_copy_and_waits_before_trying_again(self):
        self.save(HOUR)
        server.news_page()
        self.done()
        for _ in range(5):
            d = server.news_page()
            self.assertEqual((d["saved"], d["refreshing"], d["items"][0]["title"]), (True, False, "old story"))
        self.assertEqual(len(self.runs), 1)
        server.news_page(refresh=True)   # pressing Refresh asks again right away
        server.NEWS_REFRESH.wait(10)
        self.assertEqual(len(self.runs), 2)

    def test_refresh_on_a_recent_copy_keeps_its_prices_and_says_it_is_reading(self):
        self.save(60)
        self.assertFalse(server.news_page()["refreshing"])
        d = server.news_page(refresh=True)
        self.assertEqual((d["refreshing"], len(d["moves"])), (True, 1))
        self.assertTrue(server.news_page()["refreshing"])   # so the page keeps checking until the new one is in

    def test_nothing_usable_saved_waits_for_the_read(self):
        for age in (None, 25 * HOUR):
            with self.subTest(age=age):
                if age:
                    self.save(age)
                self.gate.clear()
                self.result = copy(NOW, "first")
                threading.Timer(0.05, self.gate.set).start()
                self.assertEqual(server.news_page()["items"][0]["title"], "first")

    def test_nothing_saved_and_no_answer_says_so(self):
        self.gate.set()
        self.assertEqual(server.news_page(), {"error": "news unavailable"})

    def test_a_changed_watchlist_does_not_show_the_other_stocks_copy(self):
        self.save(HOUR)
        with mock.patch.object(newsfeed, "tickers", return_value=[{"symbol": "NVDA", "source": "watch"}]):
            self.assertIsNone(newsfeed.saved(NOW))

    def test_feeds_down_keeps_the_saved_file_with_its_age(self):
        self.save(HOUR)
        before = read_json(newsfeed.CACHE)
        with mock.patch.object(newsfeed, "_fetch_news", return_value=None), mock.patch.object(newsfeed, "_chain", side_effect=OSError):
            d = newsfeed.page(NOW, refresh=True)
        after = read_json(newsfeed.CACHE)
        self.assertTrue(d["saved"])
        self.assertEqual((after["at"], after["data"]), (before["at"], before["data"]))
        self.assertTrue(newsfeed.tried_lately())
        self.assertFalse(server.news_page()["refreshing"])

    def test_the_calendar_does_not_retry_failed_news_every_minute(self):
        self.save(7 * HOUR, tried=time.time() - 30)
        self.assertEqual([e["days"] for e in server.earnings_rows(newsfeed)], [1])   # the past report is dropped
        self.assertEqual(self.runs, [])

    def test_the_calendar_shares_the_one_read_and_does_not_wait_for_it(self):
        self.save(7 * HOUR)
        server.news_page()
        self.assertEqual(len(server.earnings_rows(newsfeed)), 1)   # answers while the read is still going
        self.assertEqual(len(self.runs), 1)

    def test_with_nothing_saved_the_calendar_waits_for_the_first_read(self):
        self.result = copy(NOW)
        self.gate.set()
        self.assertEqual(len(server.earnings_rows(newsfeed)), 1)

    def test_the_calendar_gives_up_after_its_own_limit_while_the_read_carries_on(self):
        self.assertEqual(server.EARNINGS_WAIT_S, 45)
        self.result = copy(NOW)
        with mock.patch.object(server, "EARNINGS_WAIT_S", 0.05):
            self.assertEqual(server.earnings_rows(newsfeed), [])   # nothing saved and the feeds are slow
        self.assertTrue(server.NEWS_REFRESH.running)
        self.done()
        self.assertEqual(len(server.earnings_rows(newsfeed)), 1)
        self.assertEqual(len(self.runs), 1)


if __name__ == "__main__":
    unittest.main()
