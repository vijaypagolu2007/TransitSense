"""Independent V8 focus/freshness loopback checks (fictional model and feeds)."""
from copy import deepcopy
from datetime import timedelta
import json
import os
import unittest
from unittest.mock import patch

import test_v80_agent_api as f80
from transitsense import auto_commutes, evidence


class V80IndependentSecurity(unittest.TestCase):
    def fixture(self):
        f = f80.CommuteAgentApiTests("test_default_is_schedule_only_read_only_and_no_model")
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def test_overview_cannot_retrieve_or_send_remembered_history(self):
        f = self.fixture()
        seeded = f.ok("check-auto-commute", f.key | {"live": False, "remember": True})
        self.assertEqual(seeded["status"], "ok")
        before = f.digest()
        f.model = f80.ScriptedModel(["get_history", "get_current", "get_preferences", "finish"])
        with patch.object(auto_commutes, "history", wraps=auto_commutes.history) as history:
            result = f.agent(focus="overview", use_model=True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["model_status"], "invalid_fallback")
        self.assertEqual(history.call_count, 0)
        self.assertEqual(result["model_calls"], 1)
        self.assertEqual({r["id"] for r in result["evidence"]}, {"P1", "D1"})
        self.assertNotIn("get_history", [r["name"] for r in result["trace"]])
        self.assertNotIn("recent_states", json.dumps(f.model.requests))
        self.assertNotIn("get_history", [d["name"] for d in f.model.requests[0][1]])
        self.assertEqual(f.provider_calls, [])
        self.assertEqual(f.digest(), before)

    def test_expiry_checks_earliest_leg_not_newest_source_summary(self):
        f = self.fixture()
        before = f.digest()
        original = f.svc._check_auto_commute
        def earlier_leg_source(payload, **kwargs):
            self.assertIs(kwargs.get("include_freshness"), True)
            result = original(payload, **kwargs)
            self.assertEqual(result["decision"]["state"], "alternative_recommended")
            rows = result["decision"]["candidate_assessments"]
            times = [e["source_timestamps"] for r in rows for e in r["leg_evidence"]]
            canceled = next(e for r in rows for e in r["leg_evidence"] if e["disrupted"])
            # All timestamps are legitimate at check time (within 90 s).
            # Introduce distinct fixture snapshots for the same source so the
            # cancellation-bearing leg expires before the newer summary max.
            canceled["source_timestamps"]["vehicle_positions"] = result["checked_at"] - 89
            self.assertGreater(max(t["vehicle_positions"] for t in times if "vehicle_positions" in t),
                               canceled["source_timestamps"]["vehicle_positions"])
            return result
        def delay(step):
            if step == 3:
                f.advance(10)
        f.model = f80.ScriptedModel(["get_current", "get_preferences", "finish"], delay)
        with patch.object(f.svc, "_check_auto_commute", side_effect=earlier_leg_source) as planner:
            result = f.agent(focus="overview", use_model=True, live=True)
        self.assertEqual(result["status"], "ok")
        decision = f.data(result, "D1")
        self.assertEqual(decision["state"], "schedule_only", decision)
        self.assertFalse(decision["live_checked"])
        self.assertTrue(decision["live_expired_schedule_fallback"])
        self.assertEqual(decision["recommended_option"], 1)
        self.assertEqual(planner.call_count, 1)
        self.assertEqual(len(f.provider_calls), 2)
        self.assertEqual(f.digest(), before)


    def test_real_adapter_entity_age_expiry_with_fresh_headers(self):
        # Actual evidence adapter, synthetic raw fixture: only the cancellation
        # entity ages out while both version-matched feed headers are fresh.
        f = self.fixture()
        before = f.digest()
        def fetch(url):
            f.provider_calls.append(url)
            raw = deepcopy(f80.feeds(f.scenario, int(f.now.timestamp()), f.version)[url])
            if url == evidence.UPDATES:
                for entity in raw["entity"]:
                    entity["tripUpdate"]["timestamp"] = int(f.now.timestamp()) - 89
            return raw
        def delay(step):
            if step == 3:
                f.advance(10)
        f.model = f80.ScriptedModel(["get_current", "get_preferences", "finish"], delay)
        with patch("transitsense.console.get_json", side_effect=fetch):
            result = f.agent(focus="overview", use_model=True, live=True)
        self.assertEqual(result["status"], "ok", result)
        initial = f.model.requests[1][2][0]["result"]
        self.assertEqual(initial["state"], "alternative_recommended")
        decision = f.data(result, "D1")
        self.assertEqual(decision["state"], "schedule_only")
        self.assertFalse(decision["live_checked"])
        self.assertTrue(decision["live_expired_schedule_fallback"])
        self.assertEqual(decision["recommended_option"], 1)
        self.assertEqual(f.provider_calls, [evidence.POSITIONS, evidence.UPDATES])
        self.assertEqual(f.digest(), before)

    def test_malformed_raw_cancellation_cannot_change_v8_recommendation(self):
        for mutation in ("deleted_string", "deleted_number", "deleted_null",
                         "timestamp_scientific", "timestamp_float", "header_scientific",
                         "cancel_enum_float", "direction_scientific", "direction_float",
                         "direction_bool", "skip_sequence_scientific", "skip_sequence_float",
                         "skip_sequence_bool", "skip_enum_float"):
            with self.subTest(mutation=mutation):
                f = f80.CommuteAgentApiTests("test_default_is_schedule_only_read_only_and_no_model")
                try:
                    f.setUp()
                    if mutation.startswith("skip_"):
                        f.scenario = "first_skip"
                    before = f.digest()
                    def fetch(url):
                        f.provider_calls.append(url)
                        raw = deepcopy(f80.feeds(f.scenario, int(f.now.timestamp()), f.version)[url])
                        if url == evidence.UPDATES:
                            entity = raw["entity"][0]
                            update = entity["tripUpdate"]
                            if mutation.startswith("deleted_"):
                                entity["isDeleted"] = {"deleted_string": "true",
                                    "deleted_number": 1, "deleted_null": None}[mutation]
                            elif mutation == "timestamp_scientific":
                                update["timestamp"] = str(update["timestamp"]) + "e0"
                            elif mutation == "timestamp_float":
                                update["timestamp"] = float(update["timestamp"])
                            elif mutation == "header_scientific":
                                raw["header"]["timestamp"] = str(raw["header"]["timestamp"]) + "e0"
                            elif mutation == "cancel_enum_float":
                                update["trip"]["scheduleRelationship"] = 3.0
                            elif mutation.startswith("direction_"):
                                update["trip"]["directionId"] = {"direction_scientific": "0e0",
                                    "direction_float": 0.0, "direction_bool": False}[mutation]
                            elif mutation.startswith("skip_sequence_"):
                                update["stopTimeUpdate"][0]["stopSequence"] = {
                                    "skip_sequence_scientific": "1e0",
                                    "skip_sequence_float": 1.0, "skip_sequence_bool": True}[mutation]
                            elif mutation == "skip_enum_float":
                                update["stopTimeUpdate"][0]["scheduleRelationship"] = 1.0
                        return raw
                    with patch("transitsense.console.get_json", side_effect=fetch):
                        r = f.agent(focus="overview", live=True)
                    self.assertEqual(r["status"], "ok")
                    d = f.data(r, "D1")
                    self.assertEqual(d["disrupted_candidates"], 0)
                    self.assertEqual(d["recommended_option"], 1)
                    self.assertNotEqual(d["state"], "alternative_recommended")
                    self.assertEqual(f.provider_calls, [evidence.POSITIONS, evidence.UPDATES])
                    self.assertEqual(f.digest(), before)
                finally:
                    f.doCleanups()

    def test_canonical_protojson_decimal_strings_and_integer_enums_still_work(self):
        for scenario in ("first_cancel", "first_skip"):
            with self.subTest(scenario=scenario):
                f = f80.CommuteAgentApiTests("test_default_is_schedule_only_read_only_and_no_model")
                try:
                    f.setUp()
                    f.scenario = scenario
                    before = f.digest()
                    def fetch(url):
                        f.provider_calls.append(url)
                        raw = deepcopy(f80.feeds(scenario, int(f.now.timestamp()), f.version)[url])
                        raw["header"]["timestamp"] = str(raw["header"]["timestamp"])
                        for entity in raw["entity"]:
                            entity["isDeleted"] = False
                            row = entity["vehicle" if url == evidence.POSITIONS else "tripUpdate"]
                            row["timestamp"] = str(row["timestamp"])
                            row["trip"]["directionId"] = "0"
                            if url == evidence.UPDATES and scenario == "first_cancel":
                                row["trip"]["scheduleRelationship"] = 3
                            if url == evidence.UPDATES and scenario == "first_skip":
                                row["stopTimeUpdate"][0]["stopSequence"] = "1"
                                row["stopTimeUpdate"][0]["scheduleRelationship"] = 1
                        return raw
                    with patch("transitsense.console.get_json", side_effect=fetch):
                        result = f.agent(focus="overview", live=True)
                    self.assertEqual(result["status"], "ok")
                    d = f.data(result, "D1")
                    self.assertEqual(d["state"], "alternative_recommended")
                    self.assertEqual(d["disrupted_candidates"], 1)
                    self.assertEqual(d["recommended_option"], 2)
                    self.assertEqual(f.digest(), before)
                finally:
                    f.doCleanups()

    def test_clock_rollback_after_later_guard_discards_current_scope(self):
        f = self.fixture()
        before = f.digest()
        def rollback(step):
            if step == 1:
                f.advance(20)
            elif step == 2:
                # Wall-clock rollback to after initial anchor, but before the
                # check. Leave the monotonic provider-cache clock unchanged.
                f.now -= timedelta(seconds=19)
        f.model = f80.ScriptedModel(["get_current", "get_preferences", "finish"], rollback)
        result = f.agent(focus="overview", use_model=True, live=True)
        self.assertEqual(result["status"], "scope_changed", result)
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["trace"], [])
        self.assertEqual(result["model_calls"], 2)
        self.assertEqual(len(f.provider_calls), 2)
        self.assertEqual(f.digest(), before)

    def test_static_source_replaced_during_model_scope_discards_result(self):
        f = self.fixture()
        before = f.digest()
        def mutate(step):
            if step == 2:
                source = f.root / "bus.sqlite3"
                stat = source.stat()
                os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
        f.model = f80.ScriptedModel(["get_current", "get_preferences", "finish"], mutate)
        result = f.agent(focus="overview", use_model=True)
        self.assertEqual(result["status"], "scope_changed", result)
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["trace"], [])
        self.assertEqual(result["model_calls"], 2)
        self.assertEqual(f.provider_calls, [])
        self.assertEqual(f.digest(), before)


if __name__ == "__main__":
    unittest.main()
