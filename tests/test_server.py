"""The app may only run whitelisted track.py commands with validated arguments."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tracker import server  # noqa: E402


class BuildArgsTests(unittest.TestCase):
    def test_plan_with_target(self):
        self.assertEqual(server.build_args("plan", {"symbol": "$tsla", "target": "2R"}), ["plan", "TSLA", "--target", "2R"])

    def test_rejects_injection_in_symbol(self):
        for bad in ("AAPL; rm -rf ~", "--now", "AAPL\nX", "TOOLONG"):
            with self.assertRaises(server.BadInput):
                server.build_args("plan", {"symbol": bad})

    def test_rejects_bad_target(self):
        with self.assertRaises(server.BadInput):
            server.build_args("plan", {"symbol": "AAPL", "target": "--write"})

    def test_unknown_actions_cannot_run(self):
        for action in ("broker", "approve", "place", "", "app"):
            with self.assertRaises(server.BadInput):
                server.build_args(action, {})

    def test_journal_add_validates_numbers_and_time(self):
        good = {"symbol": "nvda", "entry_time": "9:38", "entry": "221.4", "exit": "219", "qty": "5", "stop": "", "date": "2026-10-21"}
        args = server.build_args("journal_add", good)
        self.assertIn("NVDA", args)
        self.assertNotIn("--stop", args)
        with self.assertRaises(server.BadInput):
            server.build_args("journal_add", {**good, "entry": "-5"})
        with self.assertRaises(server.BadInput):
            server.build_args("journal_add", {**good, "entry_time": "noon"})

    def test_follow_add_uses_follow_validation(self):
        self.assertEqual(server.build_args("follow_add", {"handle": "trader_x", "symbol": "nvda", "note": ""}),
                         ["follow", "add", "@trader_x", "NVDA"])
        with self.assertRaises(ValueError):
            server.build_args("follow_add", {"handle": "bad handle!", "symbol": "NVDA"})

    def test_morning_symbols_are_validated(self):
        self.assertEqual(server.build_args("morning", {"symbols": "tsla, nvda", "skip_scan": True}),
                         ["morning", "--no-open", "--skip-scan", "--symbols", "TSLA,NVDA"])
        with self.assertRaises(server.BadInput):
            server.build_args("morning", {"symbols": "TSLA,$(x)"})

    def test_robinhood_actions(self):
        self.assertEqual(server.build_args("robinhood_bought", {"price": "346.7", "qty": ""}), ["robinhood", "bought", "--price", "346.7"])
        self.assertEqual(server.build_args("robinhood_sold", {"price": "350.1", "qty": "4", "symbol": "aapl"}),
                         ["robinhood", "sold", "--price", "350.1", "--qty", "4.0", "--symbol", "AAPL"])
        with self.assertRaises(server.BadInput):
            server.build_args("robinhood_bought", {"price": "0"})

    def test_practice_time_format(self):
        self.assertIsNone(server.matching("", server.NOW_RE, "t", required=False))
        with self.assertRaises(server.BadInput):
            server.matching("2026-10-26 10:05; ls", server.NOW_RE, "t")


class MonitorArgsTests(unittest.TestCase):
    def test_add_and_remove_validate_the_ticker(self):
        self.assertEqual(server.monitor_args({"op": "add", "symbol": "$nvda", "for": "week"}),
                         ["monitor", "add", "NVDA", "--for", "week", "--json"])
        self.assertEqual(server.monitor_args({"op": "remove", "symbol": "brk.b"}), ["monitor", "remove", "BRK.B", "--json"])
        with self.assertRaises(server.BadInput):
            server.monitor_args({"op": "add", "symbol": "NVDA; ls"})
        with self.assertRaises(server.BadInput):
            server.monitor_args({"op": "rm", "symbol": "NVDA"})

    def test_paste_passes_text_as_one_value(self):
        args = server.monitor_args({"op": "preview", "text": "--now x\n$NVDA", "for": "day"})
        self.assertEqual(args, ["monitor", "paste", "--text=--now x\n$NVDA", "--for", "day", "--json", "--dry-run"])
        with self.assertRaises(server.BadInput):
            server.monitor_args({"op": "paste", "text": "NVDA", "for": "month"})
        with self.assertRaises(server.BadInput):
            server.monitor_args({"op": "paste", "text": "x" * (server.MAX_WATCH_TEXT + 1)})

    def test_options_args_are_validated(self):
        self.assertEqual(server.options_args({"symbol": "$stx", "kind": "put", "style": "leaps"}),
                         ["options", "STX", "--kind", "put", "--style", "leaps", "--days-out", "0", "--json"])
        self.assertEqual(server.options_args({"symbol": "STX", "out": "7"})[-3:], ["--days-out", "7", "--json"])
        for bad in ({"symbol": "STX", "kind": "straddle"}, {"symbol": "STX", "style": "monthly"}, {"symbol": "STX; ls"},
                    {"symbol": "STX", "out": "5"}, {"symbol": "STX", "out": "7; ls"}):
            with self.assertRaises(server.BadInput):
                server.options_args(bad)

    def test_option_order_args_are_validated(self):
        self.assertEqual(server.build_args("option_order", {"symbol": "sofi", "kind": "call", "style": "weekly",
                                                            "contract": "SOFI261030C00017000", "qty": "3"}),
                         ["option-order", "SOFI", "--kind", "call", "--style", "weekly", "--days-out", "0",
                          "--contract", "SOFI261030C00017000", "--qty", "3"])
        for bad in ({"contract": "SOFI; ls"}, {"qty": "0"}, {"qty": "500"}, {"qty": "-1"}, {"kind": "straddle"}):
            with self.assertRaises(server.BadInput):
                server.build_args("option_order", {"symbol": "SOFI", **bad})

    def test_only_whitelisted_static_files(self):
        self.assertEqual(set(server.STATIC), {"board.js", "ticket.js", "options.js", "news.js", "flow.js", "habits.js", "desk.js", "candles.js", "slowreads.js", "deskopts.js", "deskextra.js", "health.js", "today.js", "results.js", "plays.js", "levels.js", "lean.js", "orbchart.js", "wscards.js", "ws.js", "wsutil.js", "wsresults.js", "wsdrawer.js", "wsrecap.js", "wspalette.js", "wsdays.js", "wsalerts.js", "wsbrief.js", "wsadd.js", "wsjournal.js", "wsengines.js", "wscal.js", "wspacks.js", "wsstory.js"})


class WorkspaceTests(unittest.TestCase):
    def test_workspace_page_is_served(self):
        self.assertIn("/workspace", server.PAGES)
        self.assertTrue(server.PAGES["/workspace"].exists())

    def test_desk_contract_passes_tags_and_lean(self):
        c = {"kind": "call", "verdict": "OK", "badges": [{"tag": "ROOM TIGHT", "tone": "warn", "why": "x"}],
             "index_lean": {"lean": "calls"}, "contracts": []}
        out = server._desk_contract(c)
        self.assertEqual(out["badges"][0]["tag"], "ROOM TIGHT")
        self.assertEqual(out["index_lean"]["lean"], "calls")


class ResultsInputTests(unittest.TestCase):
    def test_bad_choices_are_refused(self):
        self.assertEqual(server.results_page({"sessions": "7"})[0], 400)
        self.assertEqual(server.results_page({"grade": "Z"})[0], 400)
        self.assertEqual(server.trade_page({"id": "../../x"})[0], 400)
        self.assertEqual(server.recap_page({"day": "tomorrow"})[0], 400)
        self.assertEqual(server.results_page({"day": "2026-13-45"})[0], 400)
        self.assertEqual(server.results_page({"day": "12/18"})[0], 400)
        self.assertEqual(server.days_page({"end": "<script>"})[0], 400)
        code, out = server.days_page({"end": "2026-12-18"})
        self.assertEqual((code, len(out["days"]), out["days"][-1]["day"]), (200, 10, "2026-12-18"))


if __name__ == "__main__":
    unittest.main()


class FramingTests(unittest.TestCase):
    """Only the Live Desk may sit inside the tracker (same origin); every other page refuses frames."""

    def _headers(self, path):
        import http.client
        import threading
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            c = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            c.request("GET", path, headers={"Host": "127.0.0.1"})
            r = c.getresponse()
            r.read()
            return r.status, dict(r.getheaders())
        finally:
            httpd.shutdown()

    def test_desk_can_be_framed_by_the_tracker_only(self):
        status, h = self._headers("/desk")
        self.assertEqual(status, 200)
        self.assertEqual(h["X-Frame-Options"], "SAMEORIGIN")
        self.assertIn("frame-ancestors 'self'", h["Content-Security-Policy"])
        self.assertIn("frame-src 'self'", h["Content-Security-Policy"])

    def test_other_pages_refuse_frames(self):
        for path in ("/", "/flow", "/news"):
            status, h = self._headers(path)
            self.assertEqual(status, 200)
            self.assertEqual(h["X-Frame-Options"], "DENY")
            self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"])
