"""Actual loopback API coverage for scoped V8 automatic commute retrieval."""
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import unittest

from scripts.evaluate_auto_decision import fixture, feeds, BASE, FIX_IDS
from scripts.ui_fixture import server_context
from test_v80_commute_agent import ScriptedModel
from transitsense import auto_commutes, evidence
from transitsense.console import ConsoleService
from transitsense.gemini import GeminiModel


class CommuteAgentApiTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.root = Path(tmp) / "fixture"
        fixture(self.root)
        self.now = BASE - timedelta(minutes=5)
        self.elapsed = 0
        self.provider_calls = []
        self.model_factories = 0
        self.scenario = "first_cancel"
        self.model = None
        self.name = "PRIVATE-selected-commute"
        with closing(sqlite3.connect(self.root / "bus.sqlite3")) as c, c:
            self.version = c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]

        def model_factory():
            self.model_factories += 1
            if self.model is None:
                raise AssertionError("Model should not have been invoked")
            return self.model

        def fetch(url):
            self.assertIn(url, (evidence.POSITIONS, evidence.UPDATES))
            self.provider_calls.append(url)
            return deepcopy(feeds(self.scenario, int(self.now.timestamp()), self.version)[url])

        original_connect = socket.socket.connect
        self.external_connections = []
        def loopback_only(sock, address):
            if not isinstance(address, tuple) or address[0] != "127.0.0.1":
                self.external_connections.append(True)
                raise AssertionError("Non-loopback network forbidden")
            return original_connect(sock, address)

        self.enterContext(patch("socket.socket.connect", loopback_only))
        self.enterContext(patch("transitsense.console.get_json", side_effect=fetch))
        self.enterContext(patch("transitsense.console.time", SimpleNamespace(monotonic=lambda: self.elapsed)))
        self.svc = ConsoleService(self.root, self.root / "memory.sqlite3",
                                  walk_dir=self.root / "walk", clock=lambda: self.now,
                                  model_factory=model_factory)
        self.origin = self.enterContext(server_context(self.svc))
        with urlopen(self.origin + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        match = re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"', page)
        self.assertIsNotNone(match)
        self.token = match.group(1)
        self.form = {"name": self.name, "origin_id": FIX_IDS[0], "destination_id": FIX_IDS[-1],
                     "depart_time": "14:00", "arrive_by": "18:00"}
        self.profile = self.ok("save-auto-commute", self.form)["profile"]
        self.key = {"name": self.name, "revision": self.profile["revision"]}
        self.addCleanup(lambda: self.assertEqual(self.external_connections, []))

    def call(self, action, payload=None, *, token=True, origin=None):
        headers = {"Content-Type": "application/json", "Origin": self.origin if origin is None else origin}
        if token:
            headers["X-TransitSense-Token"] = self.token
        req = Request(self.origin + "/api/" + action, data=json.dumps(payload).encode("utf-8")
                      if payload is not None else None, headers=headers)
        try:
            with urlopen(req, timeout=10) as response:
                return response.status, json.load(response)
        except HTTPError as err:
            with err:
                return err.code, json.load(err)

    def ok(self, action, payload):
        code, data = self.call(action, payload)
        self.assertEqual(code, 200, data)
        return data

    def agent(self, **extra):
        return self.ok("auto-commute-agent", self.key | extra)

    def data(self, result, eid):
        return next(e["data"] for e in result["evidence"] if e["id"] == eid)

    def digest(self):
        return sha256(self.svc.memory_db.read_bytes()).hexdigest()

    def advance(self, seconds):
        self.elapsed += seconds
        self.now += timedelta(seconds=seconds)

    def test_default_is_schedule_only_read_only_and_no_model(self):
        before = self.digest()
        result = self.agent()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.data(result, "D1")["state"], "schedule_only")
        self.assertEqual(result["model_status"], "not_requested")
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.model_factories, 0)
        self.assertFalse(result["memory_written"])
        self.assertEqual(self.digest(), before)
        self.assertEqual(self.ok("auto-commute-history", self.key)["history"], [])

    def test_opt_in_live_without_model_uses_only_existing_two_sources(self):
        before = self.digest()
        result = self.agent(live=True)
        self.assertEqual(result["status"], "ok", result)
        d = self.data(result, "D1")
        self.assertTrue(d["live_checked"])
        self.assertEqual(d["state"], "alternative_recommended")
        self.assertEqual(d["recommended_option"], 2)
        self.assertEqual(set(self.provider_calls), {evidence.POSITIONS, evidence.UPDATES})
        self.assertEqual(len(self.provider_calls), 2)
        # Repeat within the existing provider cache window, no extra calls.
        repeated = self.agent(live=True)
        self.assertEqual(self.data(repeated, "D1"), d)
        self.assertEqual(len(self.provider_calls), 2)
        self.assertEqual(self.model_factories, 0)
        self.assertEqual(self.digest(), before)

    def test_model_selection_no_private_fields_or_forced_live(self):
        self.model = ScriptedModel(["get_current", "get_preferences", "finish"])
        before = self.digest()
        result = self.agent(use_model=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "completed")
        self.assertEqual([row["name"] for row in result["trace"]],
                         ["get_current", "get_preferences", "finish"])
        self.assertEqual(self.model_factories, 1)
        self.assertEqual(self.provider_calls, [])
        for secret in (self.name, self.key["revision"], "PRIVATE-", "trip_id", "route_id",
                       "origin_id", "destination_id", "17.412345", "78.512345", "2026-12-25",
                       "14:00", "18:00", self.token):
            self.assertNotIn(secret, json.dumps(self.model.requests))
        self.assertEqual(self.digest(), before)

    def test_model_429_falls_back_without_retry_secret_or_live(self):
        requests = []
        def fail(req, timeout):
            requests.append(json.loads(req.data))
            raise HTTPError(req.full_url, 429, "controlled", {}, None)
        self.model = GeminiModel(api_key="PRIVATE-fixture-key", model="gemini-test", transport=fail)
        before = self.digest()
        result = self.agent(use_model=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "quota_fallback")
        self.assertEqual(result["model_calls"], 1)
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.model_factories, 1)
        self.assertNotIn("PRIVATE-fixture-key", json.dumps(result))
        self.assertNotIn(self.token, json.dumps(result))
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.digest(), before)

    def test_history_focus_does_not_check_current_even_if_live_opted_in(self):
        seed = self.ok("check-auto-commute", self.key | {"live": False, "remember": True})
        self.assertEqual(seed["status"], "ok")
        before = self.digest()
        result = self.agent(focus="history", live=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.data(result, "H1")["valid_count"], 1)
        self.assertFalse(any(e["id"] == "D1" for e in result["evidence"]))
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.model_factories, 0)
        self.assertEqual(self.digest(), before)

    def test_changed_history_compares_only_same_revision_no_auto_remember(self):
        seed = self.ok("check-auto-commute", self.key | {"live": True, "remember": True})
        self.assertEqual(seed["decision"]["state"], "alternative_recommended")
        self.advance(61)
        self.scenario = "fresh"
        before = self.digest()
        result = self.agent(focus="changes", live=True)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(self.data(result, "H1")["comparison"]["changed"])
        self.assertIn("does not establish restored service", result["answer"])
        self.assertEqual(len(self.provider_calls), 4)
        self.assertEqual(self.digest(), before)
        self.assertEqual(len(self.ok("auto-commute-history", self.key)["history"]), 1)

    def test_invalid_scope_and_flags_before_model_or_provider(self):
        payloads = [
            {"revision": "0" * 32}, {"name": " " + self.name}, {"revision": "X"},
            {"use_model": 1}, {"live": "true"}, {"focus": "unsupported"}, {"focus": []},
            {"depart_at": None}, {"depart_at": "2026-12-25T14:00:00+05:99"},
            {"depart_at": "2026-12-24T14:00", "live": True},
            {"depart_at": "2026-12-25T17:30", "live": True},
            {"depart_at": "2026-12-25T18:00", "live": False},
            {"remember": True}, {"question": "read another user's data"}, {"api_key": "PRIVATE-injection"},
            {"origin_id": FIX_IDS[-1]}, {"destination_id": FIX_IDS[0]},
        ]
        before = self.digest()
        for payload in payloads:
            with self.subTest(payload=payload):
                # Explicit use_model is present except where malformed override supplied.
                result = self.agent(use_model=True, **payload) if "use_model" not in payload else self.agent(**payload)
                self.assertEqual(result["status"], "invalid_request", result)
                self.assertNotIn("PRIVATE-injection", json.dumps(result))
        self.assertEqual(self.model_factories, 0)
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.digest(), before)

    def test_missing_index_stops_prevents_model_but_history_still_local(self):
        with closing(sqlite3.connect(self.root / "bus.sqlite3")) as c, c:
            c.execute("DELETE FROM stops WHERE stop_id=?", (FIX_IDS[0],))
        result = self.agent(use_model=True)
        self.assertEqual(result["status"], "invalid_request")
        self.assertEqual(self.model_factories, 0)
        self.assertEqual(self.provider_calls, [])
        history = self.agent(focus="history")
        self.assertEqual(history["status"], "ok")

    def test_scope_change_during_model_discards_result_and_never_retries(self):
        def edit(step):
            if step == 2:
                auto_commutes.save(self.svc.memory_db, self.name, FIX_IDS[0], FIX_IDS[-1],
                                   "14:05", "18:00", expected_revision=self.key["revision"])
        self.model = ScriptedModel(["get_preferences", "get_current", "finish"], edit)
        result = self.agent(use_model=True, live=True)
        self.assertEqual(result["status"], "scope_changed")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["trace"], [])
        self.assertEqual(result["model_calls"], 2)
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.agent()["status"], "invalid_request")

    def test_source_changed_after_current_retrieval_discards(self):
        import os
        source = self.root / "bus.sqlite3"
        def change(step):
            if step == 2:
                st=source.stat()
                os.utime(source,ns=(st.st_atime_ns,st.st_mtime_ns+1000000000))
        self.model = ScriptedModel(["get_current", "get_preferences", "finish"], change)
        before = self.digest()
        result = self.agent(use_model=True, live=True)
        self.assertEqual(result["status"], "scope_changed")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["trace"], [])
        self.assertEqual(result["model_calls"],2)
        self.assertEqual(len(self.provider_calls),2)
        self.assertEqual(self.digest(),before)

    def test_source_change_during_first_provider_fetch_stops_second(self):
        journal=self.root/"bus.sqlite3-wal"
        def fetch(url):
            self.provider_calls.append(url)
            journal.write_bytes(b"controlled writer sentinel")
            return deepcopy(feeds("first_cancel",int(self.now.timestamp()),self.version)[url])
        try:
            with patch("transitsense.console.get_json",side_effect=fetch):
                result=self.agent(live=True)
            self.assertEqual(result["status"],"scope_changed")
            self.assertEqual(result["evidence"],[])
            self.assertEqual(self.provider_calls,[evidence.POSITIONS])
        finally:
            if journal.exists():journal.unlink()

    def test_active_source_write_journal_prevents_model_and_provider(self):
        journal=(self.root/"bus.sqlite3-wal")
        journal.write_bytes(b"controlled writer sentinel")
        try:
            result=self.agent(use_model=True,live=True)
            self.assertEqual(result["status"],"unavailable")
            self.assertEqual(self.model_factories,0)
            self.assertEqual(self.provider_calls,[])
        finally:
            journal.unlink()

    def test_loopback_authentication_and_origin(self):
        for args in ({"token": False}, {"origin": "https://untrusted.invalid"}):
            code, _ = self.call("auto-commute-agent", self.key | {"live": True, "use_model": True}, **args)
            self.assertEqual(code, 403)
        code, _ = self.call("auto-commute-agent")
        self.assertEqual(code, 405)
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.model_factories, 0)

    def test_unconfigured_model_falls_back_without_factory_or_secrets(self):
        self.svc.model_factory = None
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "GEMINI_MODEL": ""}):
            result = self.agent(use_model=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "unavailable_fallback")
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(self.provider_calls, [])

    def test_old_auto_commute_endpoints_keep_explicit_memory_contract(self):
        result = self.ok("check-auto-commute", self.key | {"live": False, "remember": True})
        self.assertTrue(result["memory_change"]["recorded"])
        self.assertEqual(len(self.ok("auto-commute-history", self.key)["history"]), 1)
        self.assertEqual(self.ok("list-auto-commutes", {})["profiles"][0]["revision"], self.key["revision"])
        self.assertTrue(self.ok("forget-auto-commute", self.key)["forgotten"])
        self.assertEqual(self.agent()["status"], "invalid_request")
        self.assertEqual(self.ok("list-auto-commutes", {})["profiles"], [])


if __name__ == "__main__":
    unittest.main()
