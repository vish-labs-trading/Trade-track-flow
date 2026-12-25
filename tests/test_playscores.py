"""Remembered play scores are never stale: the same bytes as scoring from scratch, whatever changes in between."""

import copy
import datetime as dt
import json
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import events, playedge, plays, playscores, playspage, playstats  # noqa: E402
from tracker.clock import NY  # noqa: E402

NOW = dt.datetime(2026, 12, 23, 14, 0, tzinfo=NY)
DAYS = ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23")


def ts(day, minute):
    return (dt.datetime.fromisoformat(day).replace(tzinfo=NY) + dt.timedelta(minutes=minute)).timestamp()


def make_play(rnd, i):
    """A made-up play: a random walk with after-hours points, gaps and odd prices mixed in."""
    day, start = rnd.choice(DAYS), rnd.randint(9 * 60 + 30, 15 * 60)
    px = entry = round(rnd.uniform(0.2, 6), 2)
    path, m, end = [], start, rnd.randint(start, 17 * 60)
    if day == DAYS[-1]:
        end = min(end, 14 * 60)
    while m <= end:
        px = max(0.01, px * (1 + rnd.gauss(0, 0.05)))
        path.append([round(ts(day, m)), rnd.choice([round(px, 4)] * 30 + [0])])
        m += rnd.choice([1] * 40 + [15])
    expiry = (dt.date.fromisoformat(day) + dt.timedelta(days=rnd.choice((0, 0, 1, 5, 9)))).isoformat()
    return {"id": "%08x" % i, "symbol": rnd.choice(("SPY", "AAA", "BBB")), "kind": rnd.choice(("call", "put")),
            "strike": 100.0, "expiry": expiry, "contract": "X", "source": rnd.choice(("flow", "typed")),
            "alert_at": dt.datetime.fromtimestamp(ts(day, start), NY).isoformat(timespec="seconds"),
            "alert_ts": ts(day, start), "date": day, "entry": entry, "alerts": ["10:00"], "path": path,
            "prime": rnd.random() < 0.3, "status": "open"}


def text(x):
    return json.dumps(x)      # not sort_keys: the same bytes the page would send


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target, name, value in ((events, "TRADER", self.root), (playspage.playscan, "cfg", dict),
                                    (playspage.shadows, "recent", lambda today: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.path = self.root / "plays.json"
        self.fresh()

    def fresh(self):
        playscores._kept.clear()
        playspage._COSTS.clear()

    def page(self, pick=None):
        playspage._COSTS.clear()      # its own 10-minute memory is not what these tests are about
        return text(playspage.page(NOW, "newest", pick, self.path))

    def plain_page(self, pick=None):
        """The page with every score worked out from scratch."""
        with mock.patch.object(playscores, "Scores", lambda items: plays.outcome):
            return self.page(pick)


class PageTests(Base):
    def test_same_bytes_as_scoring_from_scratch_as_plays_change(self):
        for seed in range(6):
            rnd = random.Random(seed)
            items = [make_play(rnd, i) for i in range(1, 25)]
            for step in range(12):
                plays.save(items, self.path)
                pick = rnd.choice(items)["id"]
                self.assertEqual(self.page(pick), self.plain_page(pick), (seed, step))
                i = rnd.randrange(len(items))
                p = copy.deepcopy(items[i])
                change = step % 5
                if change == 0:      # a new price
                    p = plays.with_price(p, ts(p["date"], rnd.randint(600, 900)), rnd.uniform(0.1, 9))
                elif change == 1 and p["path"]:      # a point rewritten somewhere in the middle
                    p["path"][rnd.randrange(len(p["path"]))][1] = round(rnd.uniform(0.1, 20), 4)
                elif change == 2:
                    p["entry"] = round(p["entry"] * 1.4, 2)
                elif change == 3:
                    p["status"], p["expiry"] = "expired", p["date"]
                else:      # a different play under the same id
                    p = {**make_play(rnd, 999), "id": p["id"]}
                items = items[:i] + [p] + items[i + 1:]

    def test_second_page_scores_nothing_and_a_new_price_scores_one_play(self):
        rnd = random.Random(3)
        items = [make_play(rnd, i) for i in range(1, 25)]
        plays.save(items, self.path)
        self.page()
        with mock.patch.object(plays, "outcome", wraps=plays.outcome) as again:
            self.page()
            self.assertEqual(again.call_count, 0)
            items = [plays.with_price(items[0], items[0]["alert_ts"] + 60, 3.21)] + items[1:]
            plays.save(items, self.path)
            self.page()
            self.assertEqual({c.args[0]["id"] for c in again.call_args_list}, {items[0]["id"]})

    def test_missing_corrupt_or_odd_file(self):
        rnd = random.Random(4)
        plays.save([make_play(rnd, i) for i in range(1, 9)], self.path)
        good = self.page()
        self.path.write_text('{"plays": [')
        empty = self.page()
        self.assertEqual(empty, self.plain_page())
        self.path.unlink()
        self.assertEqual(self.page(), empty)
        self.assertEqual(sum(len(v) for v in playscores._kept.values()), 0)      # nothing kept for plays that are gone
        plays.save([make_play(random.Random(4), 1), "junk", {"id": "nope"}], self.path)
        self.assertEqual(self.page(), self.plain_page())
        rnd = random.Random(4)
        plays.save([make_play(rnd, i) for i in range(1, 9)], self.path)
        self.assertEqual(self.page(), good)

    def test_pages_at_the_same_time_while_the_file_changes(self):
        rnd = random.Random(5)
        versions = []
        items = [make_play(rnd, i) for i in range(1, 16)]
        for _ in range(4):
            items = [plays.with_price(p, p["alert_ts"] + rnd.randint(60, 9000), rnd.uniform(0.1, 9)) for p in items]
            versions.append(items)
        want = {text([o for p in v for o in [plays.outcome(p), plays.outcome(p, 30.0, (30,))]]) for v in versions}
        wrong = []

        def ask(seed):
            r = random.Random(seed)
            try:
                for _ in range(25):
                    mine = copy.deepcopy(r.choice(versions))
                    score = playscores.Scores(mine)
                    if text([o for p in mine for o in [score(p), score(p, 30.0, (30,))]]) not in want:
                        wrong.append("different")
            except Exception as e:  # noqa: BLE001 - collected for the assertion
                wrong.append(repr(e))
        threads = [threading.Thread(target=ask, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(wrong, [])

    def test_the_page_never_changes_a_remembered_score(self):
        rnd = random.Random(6)
        items = [make_play(rnd, i) for i in range(1, 25)]
        plays.save(items, self.path)
        self.page()
        kept = lambda: text([list(q.values()) for c in playscores._kept.values() for q in c.values()])  # noqa: E731
        before = kept()
        for p in items:
            self.page(p["id"])
        self.assertEqual(kept(), before)


class EveryInputTests(Base):
    """Change each thing plays.outcome reads, one at a time, after its score was remembered."""

    def setUp(self):
        super().setUp()
        day = "2026-12-23"
        self.play = {"id": "0000000a", "entry": 1.0, "alert_ts": ts(day, 600), "path":
                     [[ts(day, 600 + k), px] for k, px in enumerate((1.0, 0.9, 1.3, 1.1, 1.6, 1.2, 1.25))]}

    def check(self, play, stop=15.0, milestones=(25, 50, 100), differs=True):
        before = text(playscores.Scores([self.play])(self.play))
        got = text(playscores.Scores([play])(play, stop, milestones))
        self.assertEqual(got, text(plays.outcome(play, stop, milestones)))
        (self.assertNotEqual if differs else self.assertEqual)(got, before)

    def test_entry_and_alert_time(self):
        self.check({**self.play, "entry": 1.01})
        self.check({**self.play, "alert_ts": self.play["alert_ts"] + 120})

    def test_every_point_price_and_time(self):
        for i in range(len(self.play["path"])):
            for k, change in ((1, 5.0), (0, 30.0)):
                with self.subTest(point=i, part=k):
                    path = copy.deepcopy(self.play["path"])      # same length, same id
                    path[i][k] += change
                    play = {**self.play, "path": path}
                    playscores.Scores([self.play])(self.play)
                    self.assertEqual(text(playscores.Scores([play])(play)), text(plays.outcome(play)))
                    self.assertNotEqual(playscores.digest(play), playscores.digest(self.play))
        middle = copy.deepcopy(self.play["path"])
        middle[3][1] = 5.0
        self.check({**self.play, "path": middle})

    def test_points_added_removed_or_moved(self):
        path = self.play["path"]
        self.check({**self.play, "path": path + [[path[-1][0] + 60, 2.5]]})
        self.check({**self.play, "path": path[:-1]})
        self.check({**self.play, "path": []})
        swapped = [[a[0], b[1]] for a, b in zip(path, path[::-1])]
        self.check({**self.play, "path": swapped})

    def test_stop_and_milestones(self):
        self.check(self.play, stop=5.0)
        self.check(self.play, milestones=(30,))
        self.check(self.play, milestones=(25.0, 50.0, 100.0))      # equal numbers, printed differently

    def test_your_own_calendar(self):
        before = text(playscores.Scores([self.play])(self.play))
        mine = self.root / "events.json"
        for kind in ("holiday", "early_close"):
            day = "2026-12-23"
            late = {**self.play, "path": self.play["path"] + [[ts(day, 14 * 60), 9.0]]}
            playscores.Scores([late])(late)
            mine.write_text(json.dumps([{"date": day, "time": "13:00", "kind": kind, "label": "made up"}]))
            got = text(playscores.Scores([late])(late))
            self.assertEqual(got, text(plays.outcome(late)))
            mine.unlink()
            self.assertNotEqual(got, text(playscores.Scores([late])(late)))
        self.assertEqual(text(playscores.Scores([self.play])(self.play)), before)

    def test_what_it_does_not_read(self):
        """The clock, expiry, status and the rest are not inputs: the answer is the same without them."""
        self.check({**self.play, "expiry": "2020-01-01", "status": "expired", "symbol": "Z", "id": "ffffffff"}, differs=False)
        read = set()

        class Watch(dict):
            def __getitem__(self, k):
                read.add(k)
                return super().__getitem__(k)

            def get(self, k, d=None):
                read.add(k)
                return super().get(k, d)
        plays.outcome(Watch(self.play))
        self.assertEqual(read, {"entry", "alert_ts", "path"})      # a new input must join playscores.digest

    def test_a_play_it_was_not_made_with_or_cannot_read_is_scored_plainly(self):
        score = playscores.Scores([self.play])
        other = {**self.play, "entry": 2.0}
        self.assertEqual(text(score(other)), text(plays.outcome(other)))
        as_text = {**self.play, "entry": "1.0"}
        self.assertIsNone(playscores.digest(as_text))
        self.assertEqual(text(playscores.Scores([as_text])(as_text)), text(plays.outcome(as_text)))
        self.assertIsNone(playscores.digest({**self.play, "path": [[1, 2, 3], [4]]}))

    def test_memory_is_bounded(self):
        score = playscores.Scores([self.play])
        for stop in range(1, 60):
            score(self.play, float(stop))
        kept = [q for c in playscores._kept.values() for q in c.values()]
        self.assertEqual(len(kept), 1)
        self.assertLessEqual(len(kept[0]), playscores.MAX_QUESTIONS)


class SaveTests(Base):
    def test_the_plays_file_is_compact_and_reads_back_the_same(self):
        rnd = random.Random(8)
        items = [make_play(rnd, i) for i in range(1, 9)]
        plays.save(items, self.path)
        self.assertEqual(len(self.path.read_text().splitlines()), 1)
        self.assertEqual(plays.load(self.path), items)
        self.path.write_text(json.dumps({"plays": items}, indent=2))      # a file saved before this change
        self.assertEqual(plays.load(self.path), items)
        self.assertEqual([p.name for p in self.root.iterdir()], ["plays.json"])      # no temp files left


class SettledTests(unittest.TestCase):
    def test_older_and_finished_plays_need_no_path(self):
        today = dt.date(2026, 12, 23)
        base = {"alert_ts": ts("2026-12-23", 600), "date": "2026-12-23", "status": "open"}
        for change, want in (({}, False), ({"status": "expired"}, True), ({"date": "2026-12-22"}, True),
                             ({"path": [[ts("2026-12-23", 659), 1.0]]}, False), ({"path": [[ts("2026-12-23", 660), 1.0]]}, True)):
            self.assertEqual(playedge._settled({**base, **change}, today), want, change)

    def test_reports_score_plainly_when_called_alone(self):
        self.assertEqual(playstats.report([], today=dt.date(2026, 12, 23))["measured"], 0)


if __name__ == "__main__":
    unittest.main()
