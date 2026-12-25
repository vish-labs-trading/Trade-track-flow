"""Slow price and news reads must not hold up pages that only read your own files."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tracker import server  # noqa: E402

WAIT_S = 10
# Loaded by the helper command before track.py: any attempt to leave this machine is written down and refused.
NO_NETWORK = """
import os, socket
def refuse(self, address):
    with open(os.environ["NET_LOG"], "a") as f:
        f.write(repr(address) + "\\n")
    raise ConnectionRefusedError("no network in this test")
def lookup(*a, **k):
    refuse(None, a[:1])
socket.socket.connect = refuse
socket.getaddrinfo = lookup
"""
LOCAL_RUNS = (["state"], ["ticket", "--json"], ["today", "--json"], ["panels"], ["monitor", "list", "--json"],
              ["monitor", "paste", "--text=AMD NVDA", "--for", "day", "--json", "--dry-run"],
              ["callouts", "list", "--json"],
              ["callouts", "paste", "--text=AMD over 100", "--json", "--dry-run"])


class FakeRun:
    """Stands in for subprocess.run: provider commands hang until `release`; counts how many run at once."""

    def __init__(self):
        self.release, self.lock = threading.Event(), threading.Lock()
        self.now = {"local": 0, "provider": 0}
        self.peak = dict(self.now)
        self.full = threading.Event()   # set once 6 provider commands are running

    def __call__(self, cmd, **_):
        kind = "local" if cmd[cmd.index(str(server.TRACK)) + 1] in server.LOCAL_COMMANDS else "provider"
        with self.lock:
            self.now[kind] += 1
            self.peak[kind] = max(self.peak[kind], self.now[kind])
            if self.now["provider"] == 6:
                self.full.set()
        if kind == "provider":
            self.release.wait(WAIT_S)
        with self.lock:
            self.now[kind] -= 1
        return mock.Mock(stdout="{}")


class QuickSlotTests(unittest.TestCase):
    def setUp(self):
        self.fake = FakeRun()
        self.addCleanup(self.fake.release.set)
        for p in (mock.patch.object(server.subprocess, "run", self.fake),
                  mock.patch.object(server, "QUICK_SLOTS", threading.BoundedSemaphore(6)),
                  mock.patch.object(server, "LOCAL_SLOTS", threading.BoundedSemaphore(2))):
            p.start()
            self.addCleanup(p.stop)

    def start(self, args, n):
        out = [threading.Thread(target=server.run_quick, args=(args, None), daemon=True) for _ in range(n)]
        [t.start() for t in out]
        return out

    def test_local_pages_answer_while_every_provider_slot_is_busy(self):
        slow = self.start(["options", "AMD"], 16)
        self.assertTrue(self.fake.full.wait(WAIT_S))
        local = self.start(["today", "--json"], 1)[0]
        local.join(2)
        self.assertFalse(local.is_alive(), "today waited for the option cards")
        self.fake.release.set()
        [t.join(WAIT_S) for t in slow]
        self.assertEqual(self.fake.peak["provider"], 6)   # never more provider work at once than before

    def test_a_flood_of_local_requests_stays_capped_and_all_finish(self):
        local = self.start(["state"], 40)
        [t.join(WAIT_S) for t in local]
        self.assertFalse(any(t.is_alive() for t in local))
        self.assertLessEqual(self.fake.peak["local"], 2)

    def test_slots_come_back_after_a_timeout_or_a_crash(self):
        for boom in (subprocess.TimeoutExpired("x", 1), OSError("no such file")):
            with mock.patch.object(server.subprocess, "run", side_effect=boom):
                for args in (["today"], ["options", "AMD"]):
                    for _ in range(8):
                        try:
                            self.assertEqual(server.run_quick(args, None), "")
                        except OSError:
                            pass
        self.assertTrue(all(server.LOCAL_SLOTS.acquire(blocking=False) for _ in range(2)))
        self.assertTrue(all(server.QUICK_SLOTS.acquire(blocking=False) for _ in range(6)))

    def test_commands_that_can_ask_a_provider_keep_the_provider_slots(self):
        for name in ("options", "news-page", "signals", "setups", "insights", "review", "something-new"):
            self.assertIs(server._slots([name]), server.QUICK_SLOTS, name)


class LocalCommandsStayLocalTests(unittest.TestCase):
    def test_local_commands_never_touch_the_network(self):
        """Run for real with a plan, focus list, skips and pasted levels: a command that starts asking a provider
        must leave LOCAL_COMMANDS, or the number of provider calls at once would grow."""
        with tempfile.TemporaryDirectory() as d:
            root, trader = Path(d), Path(d) / "trader"
            (trader / "state").mkdir(parents=True)
            (root / "sitecustomize.py").write_text(NO_NETWORK)
            for name in ("config.json", "tracker.json"):
                (trader / name).write_text((ROOT / "examples" / "trader" / name).read_text())
            day = server.clock.now_ny().date().isoformat()
            (trader / "plan.json").write_text(json.dumps({"symbol": "AMD", "date": day, "entry": 100, "stop": 98, "target": 104, "risk_per_share": 2, "shares": 10}))
            (trader / "focus.json").write_text(json.dumps({"date": day, "hits": [{"symbol": "NVDA"}]}))
            (trader / "skips.jsonl").write_text(json.dumps({"date": day, "time": "10:15", "symbol": "AMD", "side": "call", "price": 100}) + "\n")
            log = root / "net.log"
            env = {**os.environ, "TRACKER_ROOT": d, "HOME": d, "NET_LOG": str(log), "TRADER_NO_KEYCHAIN": "1",
                   "PYTHONPATH": d, "TRADER_SKILLS_DIR": str(ROOT / "skills")}
            for args in LOCAL_RUNS:
                with self.subTest(args=args):
                    self.assertIn(args[0], server.LOCAL_COMMANDS)
                    r = subprocess.run([sys.executable, str(ROOT / "track.py")] + args, cwd=d, env=env,
                                       capture_output=True, text=True, timeout=60)
                    self.assertTrue(r.stdout.strip(), r.stderr[-300:])
                    self.assertFalse(log.exists() and log.read_text(), "%s asked a provider" % args[0])
        self.assertEqual({a[0] for a in LOCAL_RUNS}, set(server.LOCAL_COMMANDS))


if __name__ == "__main__":
    unittest.main()
