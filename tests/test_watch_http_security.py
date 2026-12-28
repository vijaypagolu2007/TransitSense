"""Independent loopback boundary checks for opt-in watch actions.

Use an inert dispatch stub: rejected calls must never reach a service (which
would be allowed to access fixed provider feeds in production).
"""
import http.client
import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest

from transitsense.webserver import make_server
from test_webserver import FakeService, MetaParser


class WatchHTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.stub = FakeService()
        self.server = make_server(self.root / "index", self.root / "memory.sqlite3",
                                  port=0, service=self.stub)
        self.addCleanup(self.server.server_close)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.shutdown)
        status, _, body = self.request("GET", "/", token=False)
        self.assertEqual(status, 200)
        parser = MetaParser()
        parser.feed(body.decode("utf-8"))
        self.token = parser.token
        self.assertTrue(self.token)

    def shutdown(self):
        self.server.shutdown()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def request(self, method, path, payload=None, *, token=True, origin=None, host=None):
        headers = {}
        if token:
            headers["X-TransitSense-Token"] = self.token
        if origin is not None:
            headers["Origin"] = origin
        if host is not None:
            headers["Host"] = host
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            conn.request(method, path, body=body, headers=headers)
            with closing(conn.getresponse()) as resp:
                return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()

    def test_watch_post_requires_exact_path_token_and_loopback_origin(self):
        endpoints = {
            "watch-start": {"name": "Fixture", "revision": "fixture-rev"},
            "watch-refresh": {"id": "fixture-session"},
            "watch-stop": {"id": "fixture-session"},
            "stop-board": {"stop_id": "fixture-stop"},
        }
        for action, payload in endpoints.items():
            path = "/api/" + action
            for method, target, kwargs in (
                ("POST", path, {"token": False, "origin": self.origin}),
                ("POST", path, {"origin": "https://evil.example"}),
                ("POST", path, {"origin": self.origin, "host": "evil.example"}),
                ("GET", path, {}),
                ("POST", path + "?id=fixture-session", {}),
                ("POST", path + "/", {}),
                ("POST", path.replace("/api/", "/api//"), {}),
            ):
                with self.subTest(method=method,target=target,headers=kwargs):
                    before = list(self.stub.calls)
                    status, headers, body = self.request(method, target, payload, **kwargs)
                    self.assertIn(status, (403, 404, 405), body)
                    self.assertEqual(before, self.stub.calls)
                    self.assertNotIn("access-control-allow-origin", headers)
                    self.assertNotIn(self.token.encode(), body)
            status, headers, body = self.request("POST", path, payload, origin=self.origin)
            self.assertEqual(status, 200, body)
            self.assertIn("no-store", headers["cache-control"])
            self.assertNotIn("access-control-allow-origin", headers)
            self.assertEqual(self.stub.calls[-1], (action, payload))
        self.assertFalse((self.root / "memory.sqlite3").exists())

    def test_no_get_watch_state_endpoint_or_bearer_via_body(self):
        for path in ("/api/watch", "/api/watch-state", "/api/watch-refresh/secret"):
            with self.subTest(path=path):
                status, _, _ = self.request("GET", path)
                self.assertIn(status, (404, 405))
        status, _, _ = self.request("POST", "/api/watch-refresh",
                                    {"id": "fixture-session", "token": self.token}, token=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.stub.calls, [])


class WatchClockBoundaryTests(unittest.TestCase):
    """Session cadence/expiry cannot be extended by wall-clock rollback."""
    def test_monotonic_cadence_survives_wall_clock_rollback(self):
        from datetime import datetime, timezone, timedelta
        from transitsense.watch_session import WatchSessions
        clock = [100.0]
        sessions = WatchSessions(lambda: clock[0])
        wall = 1_800_000_000
        departure = datetime.fromtimestamp(wall + 180, timezone.utc)
        session = sessions.start({"name": "Fixture", "revision": "r"}, departure,
                                 departure + timedelta(minutes=20), wall)
        self.assertTrue(sessions.reserve(session, wall))
        # An external wall clock update is not elapsed time.
        self.assertFalse(sessions.reserve(session, wall - 1000))
        clock[0] += 59
        self.assertFalse(sessions.reserve(session, wall - 1000))
        clock[0] += 1
        self.assertTrue(sessions.reserve(session, wall - 1000))
        clock[0] = 281
        self.assertIsNone(sessions.find(session.id, wall - 1000))

    def test_old_tab_stop_never_affects_new_session(self):
        from datetime import datetime, timezone
        from transitsense.watch_session import WatchSessions
        clock = [100.0]
        sessions = WatchSessions(lambda: clock[0])
        wall = 1_800_000_000
        depart = datetime.fromtimestamp(wall + 1800, timezone.utc)
        one = sessions.start({"name": "Fixture", "revision": "r"}, depart, None, wall)
        self.assertTrue(sessions.stop(one.id, wall))
        two = sessions.start({"name": "Fixture", "revision": "r"}, depart, None, wall)
        self.assertNotEqual(one.id, two.id)
        self.assertFalse(sessions.stop(one.id, wall))
        self.assertIs(sessions.current(wall), two)
