"""The Live Desk's slow reads take turns, so the browser always has a connection free (tracker/slowreads.js, under node)."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parent.parent / "tracker" / "slowreads.js"
STUB = """
globalThis.window = {}; const open = [], log = []; let peak = 0, clock = 0; Date.now = () => clock;
globalThis.fetch = (url, o) => new Promise((ok, fail) => { open.push({url, ok, fail}); log.push(url); peak = Math.max(peak, open.length); });
require(%s); const S = window.SlowReads, settle = () => new Promise((r) => setImmediate(r));
const finish = async (bad) => { const x = open.shift(); bad ? x.fail(new Error("dropped")) : x.ok({url: x.url}); await settle(); };
(async () => { const out = await (async () => { %s })(); console.log(JSON.stringify(out)); })();
"""


def run(body: str):
    r = subprocess.run(["node", "-e", STUB % (json.dumps(str(JS)), body)], capture_output=True, text=True, timeout=20)
    if r.returncode:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class SlowReadsTests(unittest.TestCase):
    def test_candles_go_first_and_never_more_than_four_at_once(self):
        r = run("""for (let i = 0; i < 8; i++) { S.get("lv" + i, S.BACKGROUND); S.get("opt" + i, S.NORMAL); S.get("cn" + i, S.FIRST); }
                   await settle(); while (open.length) await finish(); return {log, peak};""")
        self.assertEqual(r["peak"], 4)
        self.assertEqual(r["log"][:8], ["cn%d" % i for i in range(8)])
        self.assertEqual(len(set(r["log"])), 24)

    def test_levels_run_one_at_a_time_and_leave_room_for_the_rest(self):
        r = run("""for (let i = 0; i < 8; i++) S.get("lv" + i, S.BACKGROUND);
                   await settle(); const alone = open.length; S.get("cn", S.FIRST); await settle(); return {alone, log};""")
        self.assertEqual((r["alone"], r["log"]), (1, ["lv0", "cn"]))

    def test_a_dropped_read_reports_the_error_and_the_line_moves_on(self):
        r = run("""const got = []; for (let i = 0; i < 6; i++) S.get("a" + i, S.NORMAL).then(() => got.push("ok"), (e) => got.push(e.message));
                   await settle(); await finish(true); await finish(true); while (open.length) await finish(); return got;""")
        self.assertEqual(sorted(r), ["dropped", "dropped", "ok", "ok", "ok", "ok"])

    def test_an_old_read_is_not_starved_by_newer_important_ones(self):
        r = run("""for (let i = 0; i < 4; i++) S.get("first" + i, S.FIRST); S.get("lv", S.BACKGROUND); await settle();
                   for (let t = 0; t < 12; t++) { clock += 5000; S.get("cn" + t, S.FIRST); await settle(); await finish(); }
                   return log.indexOf("lv");""")
        self.assertGreater(r, 3)
        self.assertLess(r, 13)


if __name__ == "__main__":
    unittest.main()
