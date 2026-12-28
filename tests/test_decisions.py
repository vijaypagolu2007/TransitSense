"""Pure decision rules and clearly synthetic replays; no network or database."""
import copy
from datetime import datetime, timezone
import json
import unittest

from transitsense.decisions import REPLAY_SCENARIOS, assess, replay


def candidate(*, window=None, arrival="2026-12-25T08:40:00+05:30"):
    leg = {"route_id": "R", "departure": "2026-12-25T08:00:00+05:30",
           "arrival": arrival, "timing_basis": "schedule"}
    if window is not None:
        leg["arrival_window"] = window
        leg["timing_basis"] = "frequency_estimated"
    return {"legs": [leg], "evidence": {"mode": "bus", "feed_version": "20260901",
                                        "sha256": "a" * 64}}


def live(status, **extra):
    if status in {"route_observed", "provider_matched_trip", "board_prediction_available", "leg_prediction_available"}:
        extra.setdefault("matched_buses", 1)
    return {"status": status, "mode": "bus", "static_feed_version": "20260901",
            "static_sha256": "a" * 64,
            "legs": [{"leg_index": 0, "route_id": "R", "status": status, **extra}]}


class DecisionTests(unittest.TestCase):
    def test_no_candidate(self):
        d = assess(None, None, "2026-12-25T09:00:00+05:30")
        self.assertEqual(d["state"], "no_schedule_candidate")
        self.assertEqual(d["deadline_status"], "unknown")
        self.assertIn("not establish", d["reason"])

    def test_schedule_without_live_check(self):
        d = assess(candidate(), None)
        self.assertEqual((d["state"], d["severity"]), ("schedule_only", "neutral"))
        self.assertEqual(d["deadline_status"], "not_requested")
        self.assertEqual(d["live_confidence"], "not_checked")

    def test_within_schedule_only_not_guaranteed(self):
        d = assess(candidate(), None, "2026-12-25T09:00:00+05:30")
        self.assertEqual(d["state"], "within_schedule_only")
        self.assertTrue(d["deadline_approximate"])
        self.assertIn("not a live guarantee", d["reason"])

    def test_deadline_after_schedule_only(self):
        d = assess(candidate(), None, "2026-12-25T08:30:00+05:30")
        self.assertEqual((d["state"], d["severity"]), ("schedule_only", "caution"))
        self.assertEqual(d["deadline_status"], "after_schedule_only")

    def test_latest_arrival_window_controls_deadline(self):
        d = assess(candidate(window=["2026-12-25T08:20:00+05:30", "2026-12-25T08:50:00+05:30"]),
                   None, "2026-12-25T08:30:00+05:30")
        self.assertEqual(d["deadline_status"], "after_schedule_only")
        self.assertEqual(d["deadline_basis"], "static_arrival_window_latest")
        self.assertEqual(d["scheduled_arrival_latest"], "2026-12-25T08:50:00+05:30")

    def test_invalid_window_is_unknown_not_earlier_point(self):
        d = assess(candidate(window=["invalid", "2026-12-25T08:50:00+05:30"]),
                   None, "2026-12-25T09:00:00+05:30")
        self.assertEqual(d["deadline_status"], "unknown")
        self.assertIsNone(d["scheduled_arrival_latest"])

    def test_deadlines_use_ist_and_offsets(self):
        self.assertEqual(assess(candidate(), None, datetime(2026, 12, 25, 3, 30,
                                                           tzinfo=timezone.utc))["deadline_status"],
                         "within_schedule_only")
        self.assertEqual(assess(candidate(), None, "2026-12-25T08:30")["deadline_status"],
                         "after_schedule_only")
        self.assertEqual(assess(candidate(), None, "08:30")["deadline_status"], "unknown")

    def test_route_observed_never_confirms_trip(self):
        d = assess(candidate(), live("route_observed", matched_buses=2))
        self.assertEqual(d["state"], "route_observed")
        self.assertEqual(d["live_confidence"], "route_level_only")
        self.assertIn("do not confirm", d["reason"])

    def test_provider_prediction_cannot_change_deadline(self):
        d = assess(candidate(), live("leg_prediction_available", board_prediction=1,
                                     alight_prediction=2),
                   "2026-12-25T08:30:00+05:30")
        self.assertEqual(d["state"], "route_observed")
        self.assertEqual(d["deadline_status"], "after_schedule_only")
        self.assertEqual(d["live_confidence"], "provider_estimate_only")
        self.assertIn("not independently verified", d["reason"])
        self.assertNotIn("alight_prediction", json.dumps(d))

    def test_no_match_unknown_service(self):
        d = assess(candidate(), live("no_matched_route_observed", matched_buses=0))
        self.assertEqual((d["state"], d["severity"]), ("insufficient_live_evidence", "caution"))
        self.assertIn("not evidence that no buses", d["reason"])

    def test_stale_and_version_mismatch_are_insufficient(self):
        for state in ("unknown_source", "source_version_mismatch", "unknown_upstream_freshness"):
            with self.subTest(state=state):
                self.assertEqual(assess(candidate(), live(state))["state"], "insufficient_live_evidence")

    def test_live_index_mismatch_even_if_route_was_observed(self):
        data = live("route_observed")
        data["static_feed_version"] = "different"
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")

    def test_provider_cancellation_and_skip_do_not_rely(self):
        for state in ("provider_cancellation_reported", "provider_stop_skipped_reported"):
            with self.subTest(state=state):
                d = assess(candidate(), live(state))
                self.assertEqual((d["state"], d["severity"]), ("do_not_rely", "danger"))

    def test_relevant_no_service_and_other_notice(self):
        for effect, expected in (("NO_SERVICE", "do_not_rely"), ("SIGNIFICANT_DELAYS", "caution_advisory")):
            with self.subTest(effect=effect):
                d = assess(candidate(), live("relevant_advisory_observed",
                                             matching_advisories=1, effect_counts={effect: 1}))
                self.assertEqual(d["state"], expected)

    def test_no_relevant_metro_notice_is_not_normal(self):
        d = assess(candidate(), live("no_relevant_advisory_observed", matching_advisories=0))
        self.assertEqual(d["state"], "insufficient_live_evidence")
        self.assertIn("does not establish normal", d["reason"])

    def test_partial_leg_evidence_no_full_route_observed_claim(self):
        j = candidate()
        j["legs"].append({"route_id": "R2", "arrival": "2026-12-25T08:55:00+05:30"})
        data = live("partial_live_evidence")
        data["legs"] = [{"leg_index": 0, "route_id": "R", "status": "route_observed"},
                        {"leg_index": 1, "route_id": "R2", "status": "unknown_source"}]
        self.assertEqual(assess(j, data)["state"], "insufficient_live_evidence")
        data["legs"][1]["status"] = "provider_cancellation_reported"
        self.assertEqual(assess(j, data)["state"], "do_not_rely")

    def test_wrong_leg_route_and_missing_leg_annotation_not_observed(self):
        data = live("route_observed")
        data["legs"][0]["route_id"] = "DIFFERENT"
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")
        data["legs"] = []
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")

    def test_conflicting_duplicate_leg_cannot_supply_a_verdict(self):
        data = live("provider_cancellation_reported")
        data["legs"].append({"leg_index": 0, "route_id": "R",
                             "status": "route_observed", "matched_buses": 1})
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")

    def test_positive_annotation_requires_positive_count_exact_route_and_fresh_source(self):
        for count in (0, None, -1, True, "3"):
            with self.subTest(count=count):
                self.assertEqual(assess(candidate(), live("route_observed", matched_buses=count))["state"],
                                 "insufficient_live_evidence")
        data = live("route_observed")
        del data["legs"][0]["route_id"]
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")
        data = live("route_observed")
        data["source_details"] = {"vehicle_positions": {"status": "stale_or_future", "version_matches": True}}
        self.assertEqual(assess(candidate(), data)["state"], "insufficient_live_evidence")
        data["source_details"] = {"vehicle_positions": {"status": "fresh", "version_matches": True},
                                  "trip_updates": {"status": "stale_or_future", "version_matches": True}}
        self.assertEqual(assess(candidate(), data)["state"], "route_observed")

    def test_pure_decision_no_raw_values_or_unknown_urls(self):
        j, ev = candidate(), live("route_observed", raw_trip_id="PRIVATE-TRIP", latitude=17.412345)
        ev["sources"] = ["https://evil.example/PRIVATE-URL",
                         "https://maps.reclaim.city/tgsrtc/rt/vehicle_positions.json"]
        ev["reason"] = "PRIVATE-NOTICE-TEXT"
        ev["source_details"] = {"vehicle_positions": {"timestamp": 1790000000},
                                "raw": {"vehicle": "PRIVATE-VEHICLE"}}
        before = copy.deepcopy((j, ev))
        decision = assess(j, ev)
        self.assertEqual((j, ev), before)
        encoded = json.dumps(decision)
        self.assertNotIn("PRIVATE-", encoded)
        self.assertNotIn("17.412345", encoded)
        self.assertIn("https://maps.reclaim.city/tgsrtc/rt/vehicle_positions.json", encoded)
        self.assertEqual(decision["provenance"]["source_timestamps"], {"vehicle_positions": 1790000000})

    def test_replay_scenarios_change_decisions_and_are_labelled(self):
        expected = {"observed": "route_observed", "no_match": "insufficient_live_evidence",
                    "stale": "insufficient_live_evidence", "cancellation": "do_not_rely",
                    "metro_advisory": "caution_advisory", "version_mismatch": "insufficient_live_evidence"}
        self.assertEqual(set(REPLAY_SCENARIOS), set(expected))
        for scenario, state in expected.items():
            with self.subTest(scenario=scenario):
                result = replay(scenario)
                self.assertIs(result["synthetic"], True)
                self.assertIn("not actual live data", result["label"])
                self.assertTrue(result["changed"])
                self.assertNotEqual(result["previous"]["decision"]["state"], state)
                self.assertEqual(result["current"]["decision"]["state"], state)
                self.assertEqual(result["decision"], result["current"]["decision"])
                self.assertNotIn("https://", json.dumps(result))
                self.assertEqual(result, replay(scenario))

    def test_invalid_scenario(self):
        with self.assertRaises(ValueError):
            replay("not-a-scenario")


if __name__ == "__main__":
    unittest.main()
