"""Reject ambiguous JSON at decode; retain valid model protocol roundtrip."""
import unittest
from unittest.mock import patch
from test_gemini import Transport,Reply,KEY,MODEL,QUESTION,DECLARATIONS,content,response
from transitsense.gemini import GeminiModel,GeminiError


class DuplicateJSONProtocolTests(unittest.TestCase):
    def test_duplicate_object_names_at_every_level_rejected(self):
        rows=(
            b'{"candidates":[],"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"feed","args":{}}}]}}]}',
            b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"finish","args":{}},"functionCall":{"name":"feed","args":{}}}]}}]}',
            b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"feed","args":{"scope":"untrusted"},"args":{}}}]}}]}',
            b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"finish","\\u006eame":"feed"}}]}}]}',
            b'{"candidates":[{"content":{"role":"model","parts":[{"functionCall":{"name":"feed","args":{"fixture":1,"fixture":1}}}]}}]}',
        )
        with patch('socket.socket.connect',side_effect=AssertionError('no real network')):
            for raw in rows:
                transport=Transport(Reply(raw));model=GeminiModel(KEY,MODEL,transport=transport)
                with self.subTest(raw=raw),self.assertRaisesRegex(GeminiError,'invalid JSON'):
                    model.next_action(QUESTION,DECLARATIONS,[])
                self.assertEqual(len(transport.requests),1)

    def test_valid_raw_content_and_id_unchanged(self):
        raw=content({'thoughtSignature':'fixture-signature'},{'functionCall':{'name':'feed','args':{},'id':'fixture-call'}})
        model=GeminiModel(KEY,MODEL,transport=Transport(Reply(response(raw))))
        out=model.next_action(QUESTION,DECLARATIONS,[])
        self.assertEqual(out,{'name':'feed','args':{},'raw_content':raw})
