"""Controlled V8 read-only retrieval, model-selection and privacy regressions."""
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
import unittest

from scripts.evaluate_auto_decision import fixture, feeds, BASE, FIX_IDS
from transitsense import auto_commutes, commute_agent, evidence
from transitsense.console import ConsoleService
from transitsense.gemini import GeminiModel


class ScriptedModel:
    def __init__(self, actions, hook=None):
        self.actions = list(actions)
        self.hook = hook
        self.requests = []

    def next_action(self, question, declarations, history):
        self.requests.append(deepcopy((question, declarations, history)))
        if self.hook:
            self.hook(len(self.requests))
        action = self.actions.pop(0)
        if isinstance(action, dict):
            return action
        call = {"name": action, "args": {}}
        return {"name": action, "args": {}, "raw_content": {"role": "model", "parts": [{"functionCall": call}]}}


class CommuteAgentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "fixture"
        fixture(self.root)
        self.now = BASE - timedelta(minutes=5)
        self.elapsed = 0
        self.provider_calls = []
        self.model_calls = []
        self.read_calls = []
        self.scenario = "first_cancel"
        self.svc = ConsoleService(self.root, self.root / "memory.sqlite3",
                                  walk_dir=self.root / "walk", clock=lambda: self.now)
        self.name = "SECRET-local-saved-commute"
        self.profile = self.svc.dispatch("save-auto-commute", {
            "name": self.name, "origin_id": FIX_IDS[0], "destination_id": FIX_IDS[-1],
            "depart_time": "14:00", "arrive_by": "18:00"})["profile"]
        self.revision = self.profile["revision"]

        import sqlite3
        with closing(sqlite3.connect(self.root / "bus.sqlite3")) as c, c:
            self.version = c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]

        def fetch(url):
            self.assertIn(url, (evidence.POSITIONS, evidence.UPDATES))
            self.provider_calls.append(url)
            return deepcopy(feeds(self.scenario, int(self.now.timestamp()), self.version)[url])

        def deny(*a, **kw):
            self.fail("Real network forbidden in controlled fixture")

        for p in (patch("transitsense.console.get_json", side_effect=fetch),
                  patch("transitsense.console.time", SimpleNamespace(monotonic=lambda: self.elapsed)),
                  patch("socket.socket.connect", side_effect=deny)):
            p.start()
            self.addCleanup(p.stop)

    def advance(self, seconds):
        self.elapsed += seconds
        self.now += timedelta(seconds=seconds)

    def digest(self):
        return sha256(self.svc.memory_db.read_bytes()).hexdigest()

    def get_profile(self, name, revision):
        self.assertEqual((name, revision), (self.name, self.revision))
        return auto_commutes.get(self.svc.memory_db, name)

    def get_decision(self, name, revision, departure, live):
        self.assertEqual((name, revision), (self.name, self.revision))
        self.read_calls.append(("current", departure, live))
        return self.svc._check_auto_commute({"name": name, "revision": revision,
            "depart_at": departure, "live": live, "remember": False}, include_freshness=True)

    def get_history(self, name, revision):
        self.assertEqual((name, revision), (self.name, self.revision))
        self.read_calls.append(("history",))
        return auto_commutes.history(self.svc.memory_db, name, revision)

    def run_agent(self, **kw):
        args = {"name": self.name, "revision": self.revision, "get_profile": self.get_profile,
                "get_decision": self.get_decision, "get_history": self.get_history, "clock": lambda: self.now}
        return commute_agent.run_commute_agent(**(args | kw))

    def decision(self, result):
        return next(r["data"] for r in result["evidence"] if r["id"] == "D1")

    def past(self, result):
        return next(r["data"] for r in result["evidence"] if r["id"] == "H1")

    def seed_history(self, live=False):
        r = self.svc.dispatch("check-auto-commute", {"name": self.name, "revision": self.revision,
            "depart_at": BASE.isoformat(), "remember": True, "live": live})
        self.assertEqual(r["status"], "ok")
        self.assertTrue(r["memory_change"]["recorded"])

    def test_default_deterministic_schedule_never_model_history_or_provider(self):
        before = self.digest()
        def deny_model():
            self.fail("Model use was not opted in")
        result = self.run_agent(model_factory=deny_model)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.decision(result)["state"], "schedule_only")
        self.assertEqual(self.decision(result)["recommended_option"], 1)
        self.assertEqual(result["model_status"], "not_requested")
        self.assertFalse(result["memory_written"])
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.digest(), before)
        self.assertIn("[P1]", result["answer"])
        self.assertIn("[D1]", result["answer"])
        self.assertNotIn("[H1]", result["answer"])

    def test_model_order_and_readonly_history_comparison(self):
        self.seed_history(live=True)
        self.advance(61)
        self.scenario = "fresh"
        before = self.digest()
        model = ScriptedModel(["get_history", "get_current", "get_preferences", "finish"])
        result = self.run_agent(focus="changes", live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["model_status"], "completed")
        self.assertEqual(result["model_calls"], 4)
        self.assertEqual([r["name"] for r in result["trace"]],
                         ["get_history", "get_current", "get_preferences", "finish"])
        self.assertTrue(all(r["actor"] == "model" for r in result["trace"]))
        self.assertEqual(self.read_calls, [("history",), ("current", BASE.isoformat(), True)])
        self.assertEqual(self.past(result)["valid_count"], 1)
        self.assertTrue(self.past(result)["comparison"]["comparable"])
        self.assertTrue(self.past(result)["comparison"]["changed"])
        self.assertIn("does not establish restored service", result["answer"])
        self.assertEqual(self.digest(), before)
        self.assertFalse(result["memory_written"])
        self.assertEqual(len(self.provider_calls), 4)  # two fixture checks, each exactly two sources

    def test_model_projection_redacts_local_scope_and_raw_payload(self):
        model = ScriptedModel(["get_current", "get_preferences", "finish"])
        result = self.run_agent(live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(self.decision(result)["state"], "alternative_recommended", result)
        self.assertEqual(self.decision(result)["recommended_option"], 2)
        sent = json.dumps(model.requests)
        for forbidden in (self.name, self.revision, "PRIVATE-", "trip_id", "vehicle_id",
                          "route_id", "origin_id", "destination_id", "17.412345", "78.512345",
                          "2026-12-25", "14:00", "18:00", "latitude", "longitude", "feed_sha256"):
            self.assertNotIn(forbidden, sent)
        rendered = json.dumps(result)
        for forbidden in (self.name, self.revision, "PRIVATE-", "origin_id", "destination_id",
                          "trip_id", "vehicle_id", "17.412345", "78.512345", "raw_content"):
            self.assertNotIn(forbidden, rendered)
        self.assertIn("not verified running", result["answer"])
        self.assertEqual(len(self.provider_calls), 2)

    def test_quota_429_real_adapter_fake_transport_no_network(self):
        requests = []
        def transport(req, timeout):
            requests.append(json.loads(req.data))
            raise HTTPError(req.full_url, 429, "fixture", {}, None)
        result = self.run_agent(use_model=True, model_factory=lambda: GeminiModel(
            api_key="fixture-key", model="gemini-test", transport=transport))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "quota_fallback")
        self.assertEqual(result["model_calls"], 1)
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])
        self.assertEqual(self.provider_calls, [])
        self.assertNotIn("fixture-key", json.dumps(result))

    def test_repeat_does_not_repeat_live_retrieval(self):
        model = ScriptedModel(["get_current", "get_current", "finish"])
        result = self.run_agent(live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(result["model_calls"], 2)
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), True)])
        self.assertEqual(len(self.provider_calls), 2)

    def test_arbitrary_model_call_with_scope_args_is_rejected(self):
        bad = {"name": "get_current", "args": {"name": "OTHER", "revision": "X", "live": True},
               "raw_content": {"role": "model", "parts": [{"functionCall": {
                   "name": "get_current", "args": {"name": "OTHER", "revision": "X", "live": True}}}]}}
        model = ScriptedModel([bad])
        result = self.run_agent(use_model=True, model_factory=lambda: model)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])
        self.assertEqual(self.provider_calls, [])
        self.assertNotIn("OTHER", json.dumps(result))

    def test_early_finish_falls_back(self):
        model = ScriptedModel(["finish"])
        result = self.run_agent(use_model=True, model_factory=lambda: model)
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])

    def test_history_focus_forbids_current_model_call(self):
        self.seed_history()
        before = self.digest()
        model = ScriptedModel(["get_current"])
        result = self.run_agent(focus="history", live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.read_calls, [("history",)])
        self.assertFalse(any(r["id"] == "D1" for r in result["evidence"]))
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.digest(), before)

    def test_live_window_invalid_before_model_or_callback(self):
        def denied():
            self.fail("Model must not be called before validating live departure")
        for depart in ("2026-12-24T14:00:00+05:30", "2026-12-25T19:00:00+05:30",
                       "2026-12-25T14:00", "2026-12-25T14:00:00+05:99"):
            with self.subTest(depart=depart):
                result = self.run_agent(depart_at=depart, live=True, use_model=True, model_factory=denied)
                self.assertEqual(result["status"], "invalid_request")
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.read_calls, [])

    def test_revision_changes_during_model_step_discards_result(self):
        def hook(step):
            if step == 2:
                auto_commutes.save(self.svc.memory_db, self.name, FIX_IDS[0], FIX_IDS[-1],
                                   "14:05", "18:00", expected_revision=self.revision)
        model = ScriptedModel(["get_current", "get_preferences", "finish"], hook)
        result = self.run_agent(use_model=True, model_factory=lambda: model)
        self.assertEqual(result["status"], "scope_changed")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["trace"], [])
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(len(self.read_calls), 1)

    def test_revision_changes_during_history_read_discards_result(self):
        def changed(name, revision):
            rows = self.get_history(name, revision)
            auto_commutes.save(self.svc.memory_db, name, FIX_IDS[0], FIX_IDS[-1],
                               "14:05", "18:00", expected_revision=revision)
            return rows
        result = self.run_agent(focus="history", get_history=changed)
        self.assertEqual(result["status"], "scope_changed")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(self.provider_calls, [])

    def test_corrupt_history_rejected_not_used_as_current(self):
        self.seed_history()
        rows = self.get_history(self.name, self.revision)
        self.read_calls.clear()
        corrupt = deepcopy(rows[0])
        corrupt["summary"]["scope_key"] = "0" * 64
        corrupt["summary"]["raw_provider"] = {"vehicle_id": "SECRET-corrupt"}
        result = self.run_agent(focus="changes", get_history=lambda n, r: [corrupt])
        self.assertEqual(self.decision(result)["state"], "schedule_only")
        self.assertEqual(self.past(result)["valid_count"], 0)
        self.assertEqual(self.past(result)["discarded_count"], 1)
        self.assertFalse(self.past(result)["comparison"]["comparable"])
        self.assertNotIn("SECRET-corrupt", json.dumps(result))
        self.assertNotIn("Check remembered", result["answer"])

    def test_live_expires_after_model_delay_schedule_fallback(self):
        before = self.digest()
        def hook(step):
            if step == 3:
                self.advance(120)
        model = ScriptedModel(["get_current", "get_preferences", "finish"], hook)
        result = self.run_agent(live=True, use_model=True, model_factory=lambda: model)
        d = self.decision(result)
        self.assertEqual(result["status"], "ok")
        self.assertFalse(d["live_checked"])
        self.assertTrue(d["live_expired_schedule_fallback"])
        self.assertEqual(d["state"], "schedule_only")
        self.assertEqual(d["recommended_option"], 1)
        self.assertIn("Live evidence expired", result["answer"])
        self.assertEqual(len(self.provider_calls), 2)
        self.assertEqual(len(self.read_calls), 1)
        self.assertEqual(self.digest(), before)

    def test_forged_decision_scope_never_rendered(self):
        def corrupt(*args):
            value = self.get_decision(*args)
            value["profile"]["revision"] = "0" * 32
            value["decision"]["state"] = "provider_trip_evidence"
            return value
        result = self.run_agent(get_decision=corrupt)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(self.decision(result), {"status": "unavailable"})
        self.assertIn("No recommendation", result["answer"])
        self.assertNotIn("Fresh provider trip evidence", result["answer"])

    def test_schedule_only_and_live_history_are_not_comparable(self):
        self.seed_history(live=True)
        self.advance(61)
        result = self.run_agent(focus="changes")
        self.assertFalse(self.past(result)["comparison"]["comparable"])
        self.assertIn("Schedule-only and live-check scopes differ", result["answer"])
        self.assertEqual(len(self.provider_calls), 2)  # history seed only

    def test_overview_prohibits_model_history_retrieval(self):
        model = ScriptedModel(["get_history"])
        result = self.run_agent(use_model=True, model_factory=lambda: model)
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])
        self.assertNotIn("get_history", [x["name"] for x in model.requests[0][1]])
        self.assertFalse(any(e["id"] == "H1" for e in result["evidence"]))

    def test_matched_entity_expires_before_fresh_header(self):
        # The cancellation was 85s old at retrieval, despite fresh headers.
        # A 10s model delay invalidates the cancellation and restores schedule-only.
        def fetch(url):
            self.provider_calls.append(url)
            data = deepcopy(feeds("first_cancel", int(self.now.timestamp()), self.version)[url])
            if url == evidence.UPDATES:
                data["entity"][0]["tripUpdate"]["timestamp"] = int(self.now.timestamp()) - 85
            return data
        def hook(step):
            if step == 3:
                self.advance(10)
        model = ScriptedModel(["get_current", "get_preferences", "finish"], hook)
        with patch("transitsense.console.get_json", side_effect=fetch):
            result = self.run_agent(live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(model.requests[1][2][0]["result"]["state"], "alternative_recommended")
        d = self.decision(result)
        self.assertEqual(d["state"], "schedule_only")
        self.assertEqual(d["recommended_option"], 1)
        self.assertTrue(d["live_expired_schedule_fallback"])
        self.assertEqual(len(self.provider_calls), 2)

    def test_earlier_leg_header_expires_despite_newer_same_source_header(self):
        def stagger(*args):
            value = self.get_decision(*args)
            first = value["decision"]["candidate_assessments"][0]["leg_evidence"][0]
            first["source_timestamps"]["trip_updates"] = int(self.now.timestamp()) - 85
            return value
        def hook(step):
            if step == 3:
                self.advance(10)
        model = ScriptedModel(["get_current", "get_preferences", "finish"], hook)
        result = self.run_agent(live=True, use_model=True, model_factory=lambda: model, get_decision=stagger)
        self.assertEqual(model.requests[1][2][0]["result"]["state"], "alternative_recommended")
        self.assertTrue(self.decision(result)["live_expired_schedule_fallback"])
        self.assertEqual(len(self.provider_calls), 2)

    def test_oldest_leg_header_age_at_check_not_newest(self):
        def stagger(*args):
            value = self.get_decision(*args)
            value["decision"]["candidate_assessments"][0]["leg_evidence"][0]["source_timestamps"]["vehicle_positions"] = int(self.now.timestamp()) - 80
            return value
        result = self.run_agent(live=True, get_decision=stagger)
        d = self.decision(result)
        self.assertTrue(d["live_checked"])
        self.assertEqual(d["source_ages_seconds_at_check"]["vehicle_positions"],80)

    def test_clock_rollback_after_initial_guard_discards(self):
        def hook(step):
            if step == 1:
                self.advance(20)
            if step == 2:
                self.advance(-10)  # still later than original anchor
        model = ScriptedModel(["get_preferences", "get_current", "finish"], hook)
        result = self.run_agent(live=True, use_model=True, model_factory=lambda: model)
        self.assertEqual(result["status"], "scope_changed")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.read_calls, [])

    def test_model_unconfigured_fallback(self):
        result = self.run_agent(use_model=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "unavailable_fallback")
        self.assertEqual(result["model_calls"], 0)
        self.assertEqual(self.provider_calls, [])

    def test_raw_model_call_mismatch_rejected(self):
        model = ScriptedModel([{"name": "get_current", "args": {}, "raw_content": {
            "role": "model", "parts": [{"functionCall": {"name": "get_history", "args": {}}}]}}])
        result = self.run_agent(use_model=True, model_factory=lambda: model)
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(self.read_calls, [("current", BASE.isoformat(), False)])

    def test_focus_and_flags_strict(self):
        for kwargs in ({"focus": ["overview"]}, {"live": 1}, {"use_model": 1},
                       {"revision": "invalid"}, {"name": self.name + " "}):
            self.assertEqual(self.run_agent(**kwargs)["status"], "invalid_request")
        self.assertEqual(self.read_calls, [])
        self.assertEqual(self.provider_calls, [])


if __name__ == "__main__":
    unittest.main()
