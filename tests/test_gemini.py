"""Adapter protocol regression tests. Every request is mocked."""

import io
import json
import os
import unittest
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from transitsense.gemini import GeminiError, GeminiModel, MAX_RESPONSE, _NoRedirect


KEY = "fake-test-key-not-real"
MODEL = "gemini-test"
QUESTION = "Check the live bus feed"
DECLARATIONS = [
    {"name": "feed", "description": "Read feed summary", "parameters": {"type": "OBJECT"}},
    {"name": "finish", "description": "Finish with a verified result", "parameters": {"type": "OBJECT"}},
]


def content(*parts):
    return {"role": "model", "parts": list(parts)}


def response(raw, reason="STOP"):
    return {"candidates": [{"content": raw, "finishReason": reason}]}


class Reply(io.BytesIO):
    def __init__(self, body, status=200):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status
        self.read_size = None

    def getcode(self):
        return self.status

    def read(self, size=-1):
        self.read_size = size
        return super().read(size)


class Transport:
    def __init__(self, *results):
        self.results = list(results)
        self.requests = []
        self.timeouts = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        self.timeouts.append(timeout)
        reply = self.results.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class GeminiTests(unittest.TestCase):
    def model(self, transport):
        return GeminiModel(KEY, MODEL, transport=transport)

    def assert_rejected(self, body, message):
        t = Transport(Reply(body))
        with self.assertRaisesRegex(GeminiError, message):
            self.model(t).next_action(QUESTION, DECLARATIONS, [])

    def test_one_call_http_request(self):
        raw = content({"functionCall": {"name": "feed", "args": {}}})
        reply = Reply(response(raw))
        transport = Transport(reply)
        result = self.model(transport).next_action(QUESTION, DECLARATIONS, [])
        self.assertEqual(result, {"name": "feed", "args": {}, "raw_content": raw})
        req = transport.requests[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.full_url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-test:generateContent")
        self.assertEqual(req.get_header("X-goog-api-key"), KEY)
        self.assertNotIn(KEY, req.full_url)
        self.assertNotIn(KEY.encode(), req.data)
        payload = json.loads(req.data)
        self.assertEqual(payload["contents"], [{"role": "user", "parts": [{"text": QUESTION}]}])
        self.assertEqual(payload["tools"], [{"functionDeclarations": DECLARATIONS}])
        self.assertEqual(payload["toolConfig"]["functionCallingConfig"], {
            "mode": "ANY", "allowedFunctionNames": ["feed", "finish"],
        })
        self.assertEqual(payload["generationConfig"]["candidateCount"], 1)
        self.assertEqual(transport.timeouts, [15])
        self.assertEqual(reply.read_size, MAX_RESPONSE + 1)

    def test_model_and_key_from_environment(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": KEY, "GEMINI_MODEL": "models/" + MODEL}, clear=True):
            model = GeminiModel()
            self.assertEqual(model.model, MODEL)
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(GeminiError, "GEMINI_API_KEY"):
                GeminiModel()
            with self.assertRaisesRegex(GeminiError, "GEMINI_MODEL"):
                GeminiModel(api_key=KEY)

    def test_fixed_endpoint_rejects_injection(self):
        for value in ("https://example.com/", "models/gemini-test/other", "gemini-test?key=x",
                      "gemini-test#other", "gemini-test:anotherMethod", "../secret"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(GeminiError, "GEMINI_MODEL"):
                    GeminiModel(KEY, value)
        with self.assertRaisesRegex(GeminiError, "GEMINI_API_KEY"):
            GeminiModel("fake\r\ninjected: x", MODEL)

    def test_preserves_multi_part_signatures_and_matches_id(self):
        raw = content(
            {"thought": True, "text": "internal test marker", "thoughtSignature": "signature-one"},
            {"functionCall": {"name": "feed", "args": {}, "id": "tool123"}, "thoughtSignature": "signature-two"},
        )
        finish = content({"functionCall": {"name": "finish", "args": {"done": True}}})
        transport = Transport(Reply(response(raw)), Reply(response(finish)))
        model = self.model(transport)
        first = model.next_action(QUESTION, DECLARATIONS, [])
        history = [{**first, "result": {"status": "fresh", "count": 12}}]
        final = model.next_action(QUESTION, DECLARATIONS, history)
        self.assertEqual(final["name"], "finish")
        replay = json.loads(transport.requests[1].data)["contents"]
        self.assertEqual(replay[1], raw)
        self.assertEqual(replay[2], {"role": "user", "parts": [{"functionResponse": {
            "name": "feed", "id": "tool123", "response": {"result": {"status": "fresh", "count": 12}},
        }}]})

    def test_function_response_without_id_or_args(self):
        raw = content({"functionCall": {"name": "feed"}})
        transport = Transport(Reply(response(raw)), Reply(response(raw)))
        model = self.model(transport)
        first = model.next_action(QUESTION, DECLARATIONS, [])
        self.assertEqual(first["args"], {})
        model.next_action(QUESTION, DECLARATIONS, [{**first, "result": ["item"]}])
        replay = json.loads(transport.requests[1].data)["contents"]
        self.assertEqual(replay[2]["parts"][0]["functionResponse"], {"name": "feed", "response": {"result": ["item"]}})

    def test_history_mismatch_rejected_before_request(self):
        raw = content({"functionCall": {"name": "feed", "args": {"x": 1}}})
        transport = Transport()
        with self.assertRaisesRegex(GeminiError, "does not match"):
            self.model(transport).next_action(QUESTION, DECLARATIONS, [{
                "name": "feed", "args": {"x": 2}, "result": {}, "raw_content": raw,
            }])
        self.assertEqual(transport.requests, [])

    def test_invalid_json(self):
        self.assert_rejected(b"<!DOCTYPE html>", "invalid JSON")
        self.assert_rejected(b'{"candidates": [NaN]}', "invalid JSON")

    def test_missing_candidate_and_blocked(self):
        self.assert_rejected({}, "no single usable")
        self.assert_rejected({"candidates": []}, "no single usable")
        self.assert_rejected(response(content({"functionCall": {"name": "feed"}}), "SAFETY"), "did not complete")

    def test_no_call_parallel_and_undeclared_fail(self):
        self.assert_rejected(response(content({"text": "a"}, {"thought": True, "text": "b"})), "exactly one")
        one = {"functionCall": {"name": "feed"}}
        two = {"functionCall": {"name": "finish"}}
        self.assert_rejected(response(content(one, two)), "exactly one")
        self.assert_rejected(response(content({"functionCall": {"name": "arbitrary"}})), "undeclared")
        self.assert_rejected(response(content({"functionCall": {"name": "feed", "args": [1]}})), "invalid function call")

    def test_http_429_does_not_read_or_disclose_body(self):
        body = io.BytesIO(("private error " + KEY).encode())
        err = HTTPError("https://example.invalid/?secret=" + KEY, 429, KEY, {}, body)
        transport = Transport(err)
        with self.assertRaisesRegex(GeminiError, "429") as caught:
            self.model(transport).next_action(QUESTION, DECLARATIONS, [])
        self.assertNotIn(KEY, str(caught.exception))
        self.assertTrue(body.closed)
        self.assertTrue(caught.exception.__suppress_context__)

    def test_non_200_and_timeout_are_sanitized(self):
        reply = Reply(KEY.encode(), status=403)
        for transport in (Transport(reply), Transport(URLError(KEY)), Transport(TimeoutError(KEY))):
            with self.assertRaises(GeminiError) as caught:
                self.model(transport).next_action(QUESTION, DECLARATIONS, [])
            self.assertNotIn(KEY, str(caught.exception))
        self.assertIsNone(reply.read_size)

    def test_response_size_bound(self):
        reply = Reply(b"x" * (MAX_RESPONSE + 10))
        with self.assertRaisesRegex(GeminiError, "size limit"):
            self.model(Transport(reply)).next_action(QUESTION, DECLARATIONS, [])
        self.assertEqual(reply.read_size, MAX_RESPONSE + 1)

    def test_redirect_handler_denies_forwarding_key(self):
        transport = Transport(Reply(response(content({"functionCall": {"name": "feed"}}))))
        self.model(transport).next_action(QUESTION, DECLARATIONS, [])
        req = transport.requests[0]
        self.assertIsNone(_NoRedirect().redirect_request(req, None, 302, "Found", {}, "https://example.invalid/"))


if __name__ == "__main__":
    unittest.main()
