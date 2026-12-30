"""Tests for sending the month's hours (python -m unittest test_send). The dashboard is a
local server that answers what each test tells it to; the key is invented."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import freshfreaks

KEY = "invented-key"


class Dashboard(BaseHTTPRequestHandler):
    answer = (200, {"ok": True})
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        Dashboard.seen.append((self.headers.get("Authorization"),
                               self.headers.get("Content-Type"),
                               json.loads(self.rfile.read(size))))
        status, body = Dashboard.answer
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def day(notes, hours):
    return {"notes": notes, "hours": hours}


class SendHours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Dashboard)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/hours"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Dashboard.seen = []
        self.cfg = {"dashboard": {"url": self.url, "key": KEY}}
        days = [day("DEV-1: a thing", "40:00"), day("DEV-2: more", "37:30"),
                 day("", "40:00"), day("DEV-3: default hours", "")]
        payload = {"days": days, "default_hours": "26:30"}
        patch = mock.patch.object(freshfreaks, "month_payload", return_value=payload)
        patch.start()
        self.addCleanup(patch.stop)

    def send(self, status=200, body=None):
        Dashboard.answer = (status, {"ok": True} if body is None else body)
        return freshfreaks.send_hours(self.cfg, "2026-12")

    def test_the_total_is_the_summary_lines_number(self):
        # 40 + 37.5 + the default 26.5 for the day without hours; the day without notes is not logged.
        self.assertEqual(freshfreaks.month_total(self.cfg, "2026-12"), (104, 3))

    def test_sends_only_source_month_and_the_full_total_with_the_key(self):
        out = self.send()
        self.assertEqual(out, {"ok": True, "text": "Sent, 104 hours."})
        self.assertEqual(Dashboard.seen, [("Bearer " + KEY, "application/json",
                                           {"source": "freshfreaks", "month": "2026-12", "hours": 104})])

    def test_says_what_was_replaced(self):
        out = self.send(body={"ok": True, "id": "freshfreaks_2026-12", "hours": 104, "replaced": 96})
        self.assertEqual(out, {"ok": True, "text": "Sent, 104 hours (replaced 96)."})

    def test_a_refusal_shows_the_servers_reason(self):
        self.assertEqual(self.send(401, {"ok": False, "error": "unauthorized"}),
                         {"ok": False, "text": "Not sent (401): unauthorized."})
        self.assertEqual(self.send(400, {"ok": False, "error": "month must be YYYY-MM"}),
                         {"ok": False, "text": "Not sent (400): month must be YYYY-MM."})

    def test_an_issued_invoice_is_said_plainly(self):
        out = self.send(409, {"ok": False, "error": "invoice AF2026 13 already issued"})
        self.assertEqual(out, {"ok": False, "text": "Invoice already issued, number not changed."})

    def test_an_answer_that_is_not_json_is_still_an_outcome(self):
        self.assertEqual(self.send(400, b"<html>Bad Request</html>"),
                         {"ok": False, "text": "Not sent (400): no reason given."})
        self.assertEqual(self.send(503, b"down"),
                         {"ok": False, "text": "Not sent: the dashboard answered 503."})

    def test_a_network_failure_says_so_without_the_address_or_the_key(self):
        self.cfg["dashboard"]["url"] = "http://127.0.0.1:1/hours"
        out = freshfreaks.send_hours(self.cfg, "2026-12")
        self.assertFalse(out["ok"])
        self.assertIn("could not be reached", out["text"])
        self.assertNotIn("127.0.0.1", out["text"])
        self.assertNotIn(KEY, out["text"])

    def test_off_until_both_settings_are_there_and_says_what_to_set(self):
        for cfg, missing in (({}, "dashboard.url and dashboard.key"),
                             ({"dashboard": {"url": self.url}}, "dashboard.key"),
                             ({"dashboard": {"key": KEY}}, "dashboard.url")):
            state = freshfreaks.send_state(cfg)
            self.assertFalse(state["ready"])
            self.assertIn("Set " + missing + " in", state["off"])
            self.assertEqual(freshfreaks.send_hours(cfg, "2026-12"), {"ok": False, "text": state["off"]})
        self.assertEqual(freshfreaks.send_state(self.cfg), {"ready": True, "off": ""})
        self.assertEqual(Dashboard.seen, [])

    def test_the_page_never_gets_the_address_or_the_key(self):
        self.assertNotIn(KEY, json.dumps(freshfreaks.send_state(self.cfg)))
        self.assertNotIn(self.url, json.dumps(freshfreaks.send_state(self.cfg)))

    def test_the_key_only_goes_over_https(self):
        self.cfg["dashboard"]["url"] = "http://example.test/hours"
        self.assertEqual(freshfreaks.send_hours(self.cfg, "2026-12"),
                         {"ok": False, "text": "Not sent: dashboard.url must start with https://."})

    def test_an_empty_month_is_not_sent(self):
        with mock.patch.object(freshfreaks, "month_payload",
                               return_value={"days": [day("", "40:00")], "default_hours": "40:00"}):
            out = freshfreaks.send_hours(self.cfg, "2027-03")
        self.assertEqual(out, {"ok": False, "text": "Not sent: nothing is logged in this month."})
        self.assertEqual(Dashboard.seen, [])


if __name__ == "__main__":
    unittest.main()
