"""Fictional local replay. No real profiles, provider or model requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import sqlite3
from threading import Barrier
import unittest
from urllib.error import HTTPError

from scripts.evaluate_commute_agent import Response, body_response
from transitsense import auto_commutes, commute_agent
from transitsense.gemini import GeminiModel
import test_v160_auto_watch as watch_fixture
import test_v80_commute_agent as agent_fixture


class GuardReplay(unittest.TestCase):
    setUp = watch_fixture.AutoWatchTests.setUp
    start = watch_fixture.AutoWatchTests.start
    tick = watch_fixture.AutoWatchTests.tick
    result = watch_fixture.AutoWatchTests.result
    advance = watch_fixture.AutoWatchTests.advance

    def test_cooldown_drops_invalidated_scope_without_rechecking_feeds(self):
        token = self.start()
        self.assertIsNotNone(self.tick(token, lambda: self.result("route_observed"))["current"])
        self.guard = False
        self.assertEqual(self.tick(token), {"status": "scope_changed"})
        self.guard = True
        self.assertEqual(self.tick(token), {"status": "inactive"})
        self.assertEqual(self.calls, 1)

    def test_expiry_during_cached_read(self):
        token = self.start()
        self.tick(token, lambda: self.result("route_observed", self.wall-89))
        def slow_guard():
            self.advance(2)
            return True
        result = self.watch.tick(token, guard=slow_guard, recompute=self.result)
        self.assertEqual(result["status"], "cooldown")
        self.assertIsNone(result["current"])
        self.assertEqual(self.calls, 1)

    def test_new_positions_cannot_promote_reused_disruption_report(self):
        token = self.start()
        first = self.result("route_observed")
        stamp = self.wall - 5
        first["summary"]["source_timestamps"]["trip_updates"] = stamp
        self.tick(token, lambda: first)
        self.advance(60)
        contradictory = self.result("alternative_recommended", stamp)
        contradictory["summary"]["source_timestamps"]["trip_updates"] = stamp
        comparison = auto_commutes._comparison(first["summary"], contradictory["summary"])
        self.assertFalse(comparison["comparable"] or comparison["changed"])
        self.assertIn("conflicting", comparison["note"])
        result = self.tick(token, lambda: contradictory)
        self.assertEqual(result["status"], "evidence_unavailable")
        self.assertIsNone(result["current"])
        self.advance(60)
        fresh = self.tick(token, lambda: self.result("alternative_recommended"))
        self.assertEqual(fresh["current"]["disrupted_candidates"], 1)


class DeadlineReplay(unittest.TestCase):
    setUp = agent_fixture.CommuteAgentTests.setUp
    run_agent = agent_fixture.CommuteAgentTests.run_agent
    get_profile = agent_fixture.CommuteAgentTests.get_profile
    get_decision = agent_fixture.CommuteAgentTests.get_decision
    get_history = agent_fixture.CommuteAgentTests.get_history
    decision = agent_fixture.CommuteAgentTests.decision
    digest = agent_fixture.CommuteAgentTests.digest
    seed_history = agent_fixture.CommuteAgentTests.seed_history

    def test_margin_routes_and_local_only_fallback_after_first_tool(self):
        before = self.digest()
        baseline = self.run_agent()
        options = self.decision(baseline)["options"]
        self.assertEqual([o["route_numbers"] for o in options], [["bus", "bus"], ["fixture direct"]])
        self.assertEqual([o["deadline_margin_seconds"] for o in options], [12000, 11100])
        self.assertEqual(options[1]["scheduled_departure"], "2026-12-25T14:05:00+05:30")
        self.assertIn("3 h 20 min before", baseline["answer"])
        for fault in ("timeout", "quota", "malformed"):
            with self.subTest(fault=fault):
                sent = []
                def transport(request, timeout):
                    sent.append(json.loads(request.data))
                    if len(sent) == 1:
                        return body_response("get_current")
                    if fault == "timeout":
                        raise TimeoutError("fictional transport")
                    if fault == "quota":
                        raise HTTPError(request.full_url, 429, "fixture", {}, None)
                    return Response(b'{"candidates":')
                model = GeminiModel("fictional", "gemini-fixture", transport=transport)
                result = self.run_agent(use_model=True, model_factory=lambda: model)
                self.assertEqual(len(sent), 2)
                self.assertEqual(result["model_status"], "quota_fallback" if fault == "quota" else "unavailable_fallback")
                self.assertEqual(result["answer"], baseline["answer"])
                self.assertEqual(self.decision(result), self.decision(baseline))
                for value in ("route_numbers", "fixture direct", "scheduled_departure", "deadline_margin_seconds",
                              "2026-12-25", self.name, self.revision):
                    self.assertNotIn(value, json.dumps(sent))
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.digest(), before)

    def test_zero_late_and_no_deadline(self):
        for due, margin, selected in (("14:40", 0, 1), ("14:39", -60, None), (None, None, 1)):
            self.profile = auto_commutes.save(self.svc.memory_db, self.name, self.profile["origin_id"],
                self.profile["destination_id"], "14:00", due, expected_revision=self.revision)
            self.revision = self.profile["revision"]
            result = self.run_agent()
            d = self.decision(result)
            self.assertEqual(d["recommended_option"], selected)
            self.assertEqual(d["options"][0]["deadline_margin_seconds"], margin)
            if margin == 0:
                self.assertIn("exactly at your deadline", result["answer"])
            elif selected is None:
                self.assertIn("earlier departure", result["answer"])
                self.assertNotIn("Scheduled boarding", result["answer"])

    def test_cross_midnight_absolute_instants_and_unusable_first_route(self):
        row = {"index": 0, "transfers": 1, "deadline_status": "within_schedule_only",
               "live_state": "not_checked", "disrupted": False}
        legs = [{"departure": "2026-12-25T18:25:00Z", "route_number": "", "route_id": "hidden"},
                {"arrival": "2026-12-26T00:40:15+05:30", "route_number": "32"}]
        deadline = datetime.fromisoformat("2026-12-26T00:45:00+05:30")
        option = commute_agent._option_projection(row, {"legs": legs}, deadline)
        self.assertEqual(option["scheduled_departure"], "2026-12-25T23:55:00+05:30")
        self.assertEqual(option["deadline_margin_seconds"], 285)
        self.assertEqual(option["route_numbers"], [])
        self.assertNotIn("hidden", json.dumps(option))

    def test_excessively_nested_corrupt_history_is_discarded(self):
        self.seed_history()
        with closing(sqlite3.connect(self.svc.memory_db)) as conn, conn:
            conn.execute("UPDATE auto_commute_history SET summary=?", ("["*3000 + "]"*3000,))
        before = self.digest()
        result = auto_commutes.history_with_discarded(self.svc.memory_db, self.name, self.revision)
        self.assertEqual(result, {"rows": [], "discarded_count": 1})
        self.assertEqual(self.digest(), before)

    def test_competing_profile_edits_invalidate_only_the_previous_revision(self):
        db = self.svc.memory_db
        self.seed_history()
        other = auto_commutes.save(db, "Other", self.profile["origin_id"],
                                   self.profile["destination_id"], "12:00", "13:00")
        start = Barrier(2, timeout=5)
        def edit(due):
            start.wait()
            try:
                return auto_commutes.save(db, self.name, self.profile["origin_id"],
                    self.profile["destination_id"], "14:00", due, expected_revision=self.revision)
            except ValueError as exc:
                self.assertIn("changed", str(exc))
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = [p for p in pool.map(edit, ("16:00", "17:00")) if p]
        self.assertEqual(winners, [auto_commutes.get(db, self.name)])
        self.assertNotEqual(winners[0]["revision"], self.revision)
        self.assertFalse(auto_commutes.forget(db, self.name, self.revision))
        self.assertEqual(auto_commutes.history(db, self.name, winners[0]["revision"]), [])
        self.assertEqual(auto_commutes.get(db, "Other"), other)
