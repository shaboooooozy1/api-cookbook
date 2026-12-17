#!/usr/bin/env python3
"""Loopback tests for ``finance_chart_sandbox._download``.

``_download`` must only ever send the bearer key to the origin of the
configured base URL. These tests drive it against two real HTTP servers on
the loopback interface (a different port is a different origin) so that
redirects are followed by urllib itself rather than by a stubbed ``urlopen``.
Origins a loopback server cannot stand in for (default ports, DNS host names,
https) are checked by calling the redirect handler directly.

Standard library only, no API calls. Run from the repo root (``-B`` keeps
``__pycache__`` out of the working tree):

    python3 -B -m unittest discover -s tests/finance_chart_sandbox -v
"""

import http.server
import sys
import threading
import unittest
import urllib.request
from pathlib import Path

EXAMPLE_DIR = (
    Path(__file__).resolve().parents[2] / "docs" / "examples" / "finance-chart-sandbox"
)
sys.path.insert(0, str(EXAMPLE_DIR))
import finance_chart_sandbox as fcs  # noqa: E402

HOST = "127.0.0.1"
DUMMY_KEY = "dummy-key-not-a-real-credential"
BEARER = f"Bearer {DUMMY_KEY}"
BODY = b"date,close\n2026-01-02,1.0\n"


class _Recorder(http.server.BaseHTTPRequestHandler):
    """Record the ``Authorization`` header of each request, then redirect or serve."""

    def do_GET(self):  # noqa: N802 (http.server naming)
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        location = self.server.redirects.get(self.path)
        if location:
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args):  # keep test output quiet
        pass


class DownloadRedirectTest(unittest.TestCase):
    def _serve(self):
        server = http.server.HTTPServer((HOST, 0), _Recorder)
        server.seen, server.redirects = [], {}
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://{HOST}:{server.server_port}"

    def setUp(self):
        self.api, self.api_url = self._serve()      # stands in for the API host
        self.other, self.other_url = self._serve()  # any other origin

    def test_cross_origin_redirect_does_not_forward_key(self):
        content = "/v1/responses/r1/files/f1/content"
        self.api.redirects[content] = self.other_url + "/blob"

        body = fcs._download(self.api_url, DUMMY_KEY, content, timeout=10)

        self.assertEqual(body, BODY)
        self.assertEqual(self.api.seen, [(content, BEARER)])
        self.assertEqual(self.other.seen, [("/blob", None)])

    def test_same_origin_redirect_keeps_key(self):
        self.api.redirects["/old"] = "/new"

        body = fcs._download(self.api_url, DUMMY_KEY, "/old", timeout=10)

        self.assertEqual(body, BODY)
        self.assertEqual(self.api.seen, [("/old", BEARER), ("/new", BEARER)])

    def test_equivalent_origin_redirect_keeps_key(self):
        # Same origin, netloc spelled differently (leading zero in the port).
        self.api.redirects["/old"] = f"http://{HOST}:0{self.api.server_port}/new"

        body = fcs._download(self.api_url, DUMMY_KEY, "/old", timeout=10)

        self.assertEqual(body, BODY)
        self.assertEqual(self.api.seen, [("/old", BEARER), ("/new", BEARER)])

    def test_key_is_not_restored_when_redirected_back(self):
        self.api.redirects["/start"] = self.other_url + "/bounce"
        self.other.redirects["/bounce"] = self.api_url + "/final"

        body = fcs._download(self.api_url, DUMMY_KEY, "/start", timeout=10)

        self.assertEqual(body, BODY)
        self.assertEqual(self.api.seen, [("/start", BEARER), ("/final", None)])
        self.assertEqual(self.other.seen, [("/bounce", None)])

    def test_direct_off_origin_url_gets_no_key(self):
        body = fcs._download(
            self.api_url, DUMMY_KEY, self.other_url + "/blob", timeout=10
        )

        self.assertEqual(body, BODY)
        self.assertEqual(self.api.seen, [])
        self.assertEqual(self.other.seen, [("/blob", None)])


class RedirectOriginTest(unittest.TestCase):
    CONTENT = "https://api.perplexity.ai/v1/responses/r1/files/f1/content"

    def _keeps_key(self, newurl, old=CONTENT):
        req = urllib.request.Request(old, headers={"Authorization": BEARER})
        new = fcs._StripAuthOnCrossOrigin().redirect_request(
            req, None, 302, "Found", {}, newurl
        )
        return new.has_header("Authorization")

    def test_equivalent_origins_keep_key(self):
        for old, newurl in (
            (self.CONTENT, "https://api.perplexity.ai:443/blob"),
            (self.CONTENT, "https://API.Perplexity.AI/blob"),
            ("http://api.perplexity.ai:80/a", "http://api.perplexity.ai/b"),
        ):
            with self.subTest(newurl=newurl):
                self.assertTrue(self._keeps_key(newurl, old))

    def test_origin_changes_drop_key(self):
        for newurl in (
            "http://api.perplexity.ai/blob",  # https -> http downgrade
            "http://api.perplexity.ai:443/blob",  # scheme change, same port
            "https://api.perplexity.ai:8443/blob",
            "https://api.perplexity.ai.evil.test/blob",
            "https://api.perplexity.ai@evil.test/blob",  # host is evil.test
            "https://evil.test@api.perplexity.ai/blob",  # any userinfo
            "https://api.perplexity.ai:notaport/blob",
        ):
            with self.subTest(newurl=newurl):
                self.assertFalse(self._keeps_key(newurl))


if __name__ == "__main__":
    unittest.main()
