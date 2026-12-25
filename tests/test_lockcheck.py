"""The day-lock check on every live price: worked out once a minute or when a file changes, with the same alerts."""

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import track  # noqa: E402
from tracker import clock, livealert, livestream, lockcheck  # noqa: E402

DAY = "2026-12-22"
T0 = int(dt.datetime(2026, 12, 22, 11, 0, tzinfo=clock.NY).timestamp())   # 11:00 AM New York, a bar boundary
CONFIG = {"lockout_after_losses": 3, "cooldown_after_loss_min": 5, "max_daily_loss_usd": 500, "flat_by": "15:55",
          "no_entries_before": "10:00"}


def loss(n, at="10:58"):
    return {"id": "t%d" % n, "date": DAY, "symbol": "AA", "side": "long", "kind": "stock", "entry_time": "10:3%d" % n,
            "exit_time": at, "entry": 10.0, "exit": 9.0, "qty": 1, "stop": 9.5, "source": "manual"}


class Folder(unittest.TestCase):
    """A made-up trader/ folder and a clock the test moves."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now_s = float(T0)
        names = {"CONFIG": "config.json", "TRACKER_CFG": "tracker.json", "JOURNAL": "journal.json",
                 "PLANS": "plans.jsonl", "SITOUT": "sitout.json", "TRADER": ""}
        now = lambda *_: dt.datetime.fromtimestamp(self.now_s, clock.NY)   # noqa: E731
        patches = [mock.patch.object(track, k, self.dir / v) for k, v in names.items()]
        patches += [mock.patch.object(clock, "now_ny", now), mock.patch.object(livestream.time, "time", lambda: self.now_s),
                    mock.patch.object(livestream, "append_jsonl", lambda *a: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        (self.dir / "state").mkdir()
        self.save("config.json", CONFIG)
        self.save("tracker.json", {"speak_alerts": False})
        self.save("journal.json", {"trades": []})

    def save(self, name, data):
        track.write_json(self.dir / name, data)

    def plain(self, today):
        lock = track.today_lock(today)
        return lock["why"] if lock.get("locked") else ""


class RememberedLockTests(Folder):
    def counted(self):
        real, calls = track.today_lock, []

        def today_lock(*a):
            calls.append(a)
            return real(*a)
        p = mock.patch.object(track, "today_lock", today_lock)
        p.start()
        self.addCleanup(p.stop)
        return calls

    def test_many_prices_in_a_minute_work_the_lock_out_once(self):
        calls, locked = self.counted(), track.live_locked()
        for i in range(500):
            self.now_s = T0 + i * 0.1
            self.assertEqual(locked(DAY), "")
        self.assertEqual(len(calls), 1)

    def test_every_file_the_lock_reads_is_noticed_on_the_very_next_price(self):
        calls, locked = self.counted(), track.live_locked()
        paths = [self.dir / n for n in ("config.json", "tracker.json", "journal.json", "state/broker.json", "plans.jsonl", "sitout.json")]
        locked(DAY)
        for p in paths:
            for step in ("write", "same size", "append", "remove"):
                n, was = len(calls), p.read_text() if p.exists() else None
                if step == "append":
                    with open(p, "a") as fh:
                        fh.write("\n")
                elif step == "remove":
                    p.unlink()
                else:
                    track.write_json(p, {**CONFIG, "zz": 1 if step == "write" else 2})
                if step == "remove" and p.name == "config.json":
                    p.write_text(was)   # the app can't run without it
                self.assertEqual(locked(DAY), self.plain(DAY), (p.name, step))
                self.assertGreaterEqual(len(calls), n + 2, (p.name, step))   # one by locked, one by plain
                n = len(calls)
                locked(DAY)
                self.assertEqual(len(calls), n)

    def test_every_file_the_lock_opens_is_in_the_watched_list(self):
        opened, real_json, real_lines = set(), track.read_json, track.read_jsonl
        with mock.patch.object(track, "read_json", lambda p, *a: (opened.add(Path(p)), real_json(p, *a))[1]), \
                mock.patch.object(track, "read_jsonl", lambda p: (opened.add(Path(p)), real_lines(p))[1]):
            track.today_lock(DAY)
        self.assertEqual(opened, set(track.lock_files()))

    def test_a_cool_down_ends_on_its_minute_with_no_file_change(self):
        self.save("journal.json", {"trades": [loss(1)]})
        locked = track.live_locked()
        for s in range(0, 600, 5):
            self.now_s = T0 + s
            self.assertEqual(locked(DAY), self.plain(DAY), s)
        self.now_s = T0 + 60
        self.assertIn("Cool-down", locked(DAY))
        self.now_s = T0 + 3 * 60
        self.assertEqual(locked(DAY), "")

    def test_another_day_is_worked_out_again(self):
        self.save("journal.json", {"trades": [loss(i) for i in range(3)]})
        locked = track.live_locked()
        self.assertIn("3 losing trades", locked(DAY))
        self.assertEqual(locked("2026-12-23"), "")

    def test_a_file_that_cannot_be_checked_means_no_remembering(self):
        calls, locked = self.counted(), track.live_locked()
        with mock.patch.object(lockcheck.os, "stat", side_effect=PermissionError("no")):
            for _ in range(3):
                self.assertEqual(locked(DAY), "")
        self.assertEqual(len(calls), 3)

    def test_a_failed_check_is_not_remembered(self):
        answers = [ValueError("half-written"), "locked"]

        def work():
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        r = lockcheck.Remembered()
        with self.assertRaises(ValueError):
            r.get("k", [], work)
        self.assertEqual(r.get("k", [], work), "locked")

    def test_a_change_during_the_check_is_seen_by_the_next_price(self):
        p, r = self.dir / "journal.json", lockcheck.Remembered()

        def work():
            seen = p.read_text()
            self.save("journal.json", {"trades": [loss(1)]})   # saved just after it was read
            return seen
        r.get("k", [p], work)
        self.assertEqual(r.get("k", [p], p.read_text), p.read_text())


class SameAlertsTests(Folder):
    """One made-up session replayed with the plain check and the remembered one: same alerts at the same prices."""

    def replay(self, locked):
        self.save("journal.json", {"trades": []})
        sent, at = [], []
        w = livestream.Watcher(lambda: (track.load_config(), track.load_tracker_cfg()), locked,
                               send=lambda a: (sent.append(a), at.append(self.now_s - T0)))
        w.record_paths = lambda now: None
        w.status = {**w.status, "state": "live"}
        w.levels = {s: livealert.Levels(s, 150.0, 149.0, 1.0, put_level=140.0) for s in ("AA", "BB", "CC")}
        w.exits = {"HELD": livealert.Exit("HELD", 95.0, 120.0)}
        for i in range(1700):
            s = i * 0.8
            self.now_s = T0 + s
            if i == 700:   # 560 s: a losing trade is saved between two prices, just before the 10-minute close
                self.save("journal.json", {"trades": [loss(1, at="11:09")]})
            sym = ("AA", "BB", "CC", "HELD")[i % 4]
            px = {"AA": 149.5 if s < 60 else 150.6, "BB": 150.4 if s > 420 else 149.0, "CC": 139.5 if s > 1000 else 145.0,
                  "HELD": 94.5 if s > 700 else 100.0}[sym]
            w.handle({"symbol": sym, "price": px, "epoch_s": self.now_s}, True, DAY)
            w.tick_clock(True, DAY)
        return list(zip(at, sent))

    def test_alerts_stops_and_times_are_identical(self):
        before = self.replay(self.plain)
        after = self.replay(track.live_locked())
        self.assertEqual(before, after)
        kinds = {a.kind for _, a in before}
        self.assertTrue({"CROSSING", "GO", "PUTGO", "SELL"} <= kinds, kinds)
        locked_out = [a for _, a in before if "Cool-down" in a.body or "Cool-down" in a.title]
        self.assertTrue(locked_out, [a.title for _, a in before])


if __name__ == "__main__":
    unittest.main()
