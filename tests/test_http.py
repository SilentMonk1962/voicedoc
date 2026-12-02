"""post_json against a real local HTTP server (stdlib), no internet needed."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from voicedoc.errors import PermanentError, TransientError
from voicedoc.providers.http import post_json


def serve(statuses):
    """Server answering with the given statuses in order (last one repeats)."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            code = statuses[min(len(hits), len(statuses) - 1)]
            hits.append(code)
            body = json.dumps({"text": "ok"} if code == 200 else {"error": {"message": "boom %d" % code}}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


class HttpTests(unittest.TestCase):
    def call(self, statuses, retries=2):
        srv, hits = serve(statuses)
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        sleeps = []
        url = "http://127.0.0.1:%d/x" % srv.server_port
        try:
            out = post_json(url, {}, {"a": 1}, retries=retries, sleep=sleeps.append)
            return out, hits, sleeps
        except Exception as e:
            return e, hits, sleeps

    def test_success(self):
        out, hits, _ = self.call([200])
        self.assertEqual((out, hits), ({"text": "ok"}, [200]))

    def test_retries_5xx_then_succeeds(self):
        out, hits, sleeps = self.call([503, 502, 200])
        self.assertEqual(out, {"text": "ok"})
        self.assertEqual(hits, [503, 502, 200])
        self.assertEqual(len(sleeps), 2)

    def test_429_and_408_are_retried(self):
        for code in (429, 408):
            out, hits, _ = self.call([code, 200])
            self.assertEqual(hits, [code, 200])

    def test_fail_fast_on_400_401_402(self):
        for code in (400, 401, 402, 404):
            out, hits, sleeps = self.call([code])
            self.assertIsInstance(out, PermanentError, code)
            self.assertEqual(hits, [code])               # exactly one request, no retry
            self.assertEqual(sleeps, [])
            self.assertIn("boom", str(out))

    def test_exhausted_retries_become_transient(self):
        out, hits, _ = self.call([500], retries=2)
        self.assertIsInstance(out, TransientError)
        self.assertEqual(len(hits), 3)

    def test_connection_refused_is_transient(self):
        sleeps = []
        with self.assertRaises(TransientError):
            post_json("http://127.0.0.1:9/x", {}, {}, retries=1, timeout=2, sleep=sleeps.append)
        self.assertEqual(len(sleeps), 1)


if __name__ == "__main__":
    unittest.main()
