"""Offline regression tests of the fixed provider GET URL/redirect policy."""
from io import BytesIO
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request

from transitsense import live


class LiveTransportTests(unittest.TestCase):
    def test_unapproved_urls_rejected_before_transport(self):
        for url in (None, [], "http://maps.reclaim.city/tgsrtc/rt/status.json",
                    "https://evil.invalid/status.json", "http://127.0.0.1:8765/",
                    live.BUS_BASE + "status.json?x=1"):
            with self.subTest(url=url), patch.object(live, "build_opener") as opener:
                with self.assertRaisesRegex(ValueError, "Unsupported live feed URL"):
                    live.get_json(url)
                opener.assert_not_called()

    def test_redirect_handler_refuses_every_destination(self):
        handler = live._NoRedirect()
        for status in (301, 302, 303, 307, 308):
            for destination in (live.BUS_BASE + "trip_updates.json", "https://evil.invalid/", "http://127.0.0.1/"):
                with self.subTest(status=status, destination=destination):
                    self.assertIsNone(handler.redirect_request(Request(live.BUS_BASE + "status.json"), None,
                                                               status, "redirect", {}, destination))

    def test_get_uses_no_redirect_handler_and_fixed_https_url(self):
        for url in live.LIVE_URLS:
            with self.subTest(url=url), patch.object(live, "build_opener") as opener:
                response = MagicMock()
                response.__enter__.return_value = response
                response.read.return_value = b'{"ok":true}'
                opener.return_value.open.return_value = response
                self.assertEqual(live.get_json(url), {"ok": True})
                self.assertIsInstance(opener.call_args.args[0], live._NoRedirect)
                request = opener.return_value.open.call_args.args[0]
                self.assertEqual(request.full_url, url)
                self.assertEqual(request.get_method(), "GET")
                response.read.assert_called_once_with(live.MAX_RESPONSE + 1)

    def test_http_failure_closes_response_without_leaking_location(self):
        fp = BytesIO(b"provider body")
        error = HTTPError(live.BUS_BASE + "status.json", 302,
                          "PRIVATE_REDIRECT_URL", {"Location": "http://127.0.0.1/"}, fp)
        with patch.object(live, "build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaisesRegex(ValueError, "Live feed request failed or redirected") as cm:
                live.get_json(live.BUS_BASE + "status.json")
            self.assertNotIn("PRIVATE", str(cm.exception))
            self.assertTrue(fp.closed)


if __name__ == "__main__":
    unittest.main()
