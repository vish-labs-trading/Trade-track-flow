"""Home-server commands, with SSH, rsync and the browser faked: nothing here connects anywhere."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import remote  # noqa: E402

CFG = {"hosts": ["me@100.1.2.3", "me@192.168.0.9"], "dir": "trader-tracker", "port": 8765}


def done(code=0, out=""):
    return subprocess.CompletedProcess([], code, out, "")


class FakeRun:
    """Answers each command by a rule; records every call."""
    def __init__(self, rules):
        self.rules, self.calls = rules, []

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        text = " ".join(cmd)
        for needle, answer in self.rules:
            if needle in text:
                return answer(cmd) if callable(answer) else answer
        return done()


class ConfigTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "remote.json"
            p.write_text(json.dumps(data))
            return remote.load_config(p)

    def test_good_config(self):
        self.assertEqual(self.load(CFG)["hosts"], CFG["hosts"])

    def test_missing_file_explains(self):
        with self.assertRaises(remote.RemoteError):
            remote.load_config(Path("/nonexistent/remote.json"))

    def test_rejects_shell_tricks(self):
        for bad in ({"hosts": ["me@x; rm -rf ~"]}, {"hosts": ["me@x"], "dir": "../etc"},
                    {"hosts": ["me@x"], "dir": "a b"}, {"hosts": ["me@x"], "port": 80}, {"hosts": []}):
            with self.assertRaises(remote.RemoteError, msg=bad):
                self.load(bad)


class HostTests(unittest.TestCase):
    def test_falls_back_to_second_host(self):
        run = FakeRun([("me@100.1.2.3 true", done(255)), ("me@192.168.0.9 true", done(0))])
        self.assertEqual(remote.pick_host(CFG, run), "me@192.168.0.9")

    def test_none_reachable(self):
        with self.assertRaises(remote.RemoteError):
            remote.pick_host(CFG, FakeRun([(" true", done(255))]))


class ScriptTests(unittest.TestCase):
    def test_start_script_updates_then_starts_once(self):
        s = remote.start_script(CFG)
        self.assertIn("git merge -q --ff-only origin/main", s)
        self.assertIn("pgrep -f '[t]rack.py app --port 8765'", s)
        self.assertIn("PYTHONPATH=$HOME/trader-tracker/.deps", s)
        self.assertIn("--no-open", s)

    def test_check_cannot_match_itself(self):
        import re
        pat = remote._app_pattern(8765)
        self.assertIsNone(re.search(pat, remote.start_script(CFG)))
        self.assertIsNotNone(re.search(pat, "python3 track.py app --port 8765 --no-open"))

    def test_rsync_never_deletes(self):
        self.assertNotIn("--delete", remote.rsync_args("a/", "b/"))


class StartStopTests(unittest.TestCase):
    def marker(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        m = Path(d.name) / ".moved-to-server"
        m.write_text("x")
        return m

    def setUp(self):
        self.out, self.opened = [], []
        p = [mock.patch.object(remote, "port_busy", return_value=False),
             mock.patch.object(remote, "wait_ready", return_value=True),
             mock.patch.object(remote, "SOCKET", Path(tempfile.gettempdir()) / "tt-test-no-such.sock"),
             mock.patch.object(remote, "MOVED", self.marker())]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def test_refuses_while_the_mac_copy_runs(self):
        run = FakeRun([("pgrep -f [t]rack.py app", done(0))])
        with self.assertRaises(remote.RemoteError):
            remote.cmd_start(CFG, run, self.out.append, self.opened.append)
        self.assertFalse(any(c[0] == "ssh" for c in run.calls))

    def test_start_runs_script_opens_tunnel_and_page(self):
        run = FakeRun([("pgrep -f [t]rack.py app", done(1)), ("cd ~/trader-tracker", done(0, "started\nabc1234\n"))])
        self.assertEqual(remote.cmd_start(CFG, run, self.out.append, self.opened.append), 0)
        tunnel = [c for c in run.calls if "-L" in c]
        self.assertEqual(tunnel[0][tunnel[0].index("-L") + 1], "8765:127.0.0.1:8765")
        self.assertEqual(self.opened, ["http://127.0.0.1:8765/workspace"])
        self.assertIn("started", self.out[0])

    def test_stop_then_backup_without_delete(self):
        run = FakeRun([("kill -TERM", done(0, "stopped\n"))])
        self.assertEqual(remote.cmd_stop(CFG, run, self.out.append), 0)
        sync = [c for c in run.calls if c[0] == "rsync"][0]
        self.assertEqual(sync[-2], "me@100.1.2.3:trader-tracker/trader/")
        self.assertTrue(sync[-1].endswith("/trader/"))
        self.assertIn("Stopped on the server.", self.out)

    def test_stop_never_copies_back_before_the_move(self):
        remote.MOVED.unlink()
        run = FakeRun([("kill -TERM", done(0, "stopped\n"))])
        remote.cmd_stop(CFG, run, self.out.append)
        self.assertFalse(any(c[0] == "rsync" for c in run.calls))


class MoveTests(unittest.TestCase):
    def test_refuses_when_server_has_data(self):
        run = FakeRun([("pgrep -f track.py app --port 8765\n", done(1)), ("journal.json", done(0, "data\n")),
                       ("pgrep", done(1))])
        with self.assertRaises(remote.RemoteError):
            remote.cmd_move(CFG, False, run, print)
        self.assertFalse(any(c[0] == "rsync" for c in run.calls))

    def test_copies_then_checks(self):
        run = FakeRun([("journal.json", done(0, "")), ("pgrep", done(1))])
        out = []
        with tempfile.TemporaryDirectory() as d, mock.patch.object(remote, "MOVED", Path(d) / "m"):
            self.assertEqual(remote.cmd_move(CFG, False, run, out.append), 0)
            self.assertTrue((Path(d) / "m").exists())
        syncs = [c for c in run.calls if c[0] == "rsync"]
        self.assertEqual(len(syncs), 2)
        self.assertIn("-n", syncs[1])
        self.assertIn("Copied and checked", out[0])


if __name__ == "__main__":
    unittest.main()
