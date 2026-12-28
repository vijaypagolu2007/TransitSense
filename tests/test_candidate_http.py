"""Windows loopback regressions using a disposable in-memory service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import threading
import unittest

from test_webserver import FakeService, MetaParser
from transitsense.webserver import make_server, MAX_JSON_BYTES, TOKEN_HEADER


class RejectedRequestTests(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        server = self.enterContext(make_server(None, None, port=0, service=self.service))
        self.address = server.server_address
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        with closing(HTTPConnection(*self.address, timeout=3)) as client:
            client.request("GET", "/")
            with client.getresponse() as response:
                parser = MetaParser()
                parser.feed(response.read().decode())
                self.token = parser.token

    def check_recovery(self):
        with closing(HTTPConnection(*self.address, timeout=3)) as client:
            client.request("GET", "/api/state", headers={TOKEN_HEADER: self.token})
            with client.getresponse() as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["status"], "ok")
        self.assertEqual(self.service.calls, [])
        self.assertEqual(self.service.state_calls, 1)

    def test_rejections_return_complete_json_when_body_sent_separately(self):
        def request(i):
            method, path, extra, status = (
                ("POST", "/api/check", {}, 403),
                ("POST", "/api/check", {"Origin": "https://example.invalid"}, 403),
                ("GET", "/api/check", {}, 405),
                ("POST", "/api/check?ignored", {}, 404),
            )[i % 4]
            body = b'{"fictional":"unwanted"}' + b' ' * (16384 if i % 3 == 0 else 0)
            with closing(HTTPConnection(*self.address, timeout=5)) as client:
                client.putrequest(method, path)
                client.putheader("Content-Length", str(len(body)))
                client.putheader("Content-Type", "application/json")
                for key, value in extra.items():
                    client.putheader(key, value)
                client.endheaders()
                client.send(body)
                with client.getresponse() as response:
                    self.assertEqual(response.status, status)
                    data = response.read()
                    self.assertEqual(json.loads(data)["status"], "error")
                    self.assertNotIn(b"unwanted", data)
                    self.assertNotIn(self.token.encode(), data)
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(request, range(40)))
        self.check_recovery()

    def test_missing_token_reply_precedes_body_and_never_blocks_next_request(self):
        with closing(HTTPConnection(*self.address, timeout=3)) as client:
            client.putrequest("POST", "/api/check")
            client.putheader("Content-Length", str(MAX_JSON_BYTES))
            client.endheaders()
            with client.getresponse() as response:
                self.assertEqual(response.status, 403)
                self.check_recovery()
                self.assertEqual(json.loads(response.read())["status"], "error")
