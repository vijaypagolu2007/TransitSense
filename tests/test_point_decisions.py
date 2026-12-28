"""Synthetic decision policy regressions; no provider/network requests."""
import copy
import unittest
from datetime import datetime, timezone

from transitsense.point_decisions import (
    assess_point, build_memory_summary, compare_memory, static_leg_key,
)

NOW = 1798192800
HASH = {"bus": "a"*64, "metro": "b"*64}
GRAPH = "c"*64
SCOPE = "d"*64
VERSION = {"bus": "bus20260901", "metro": "metro20260901"}
META = {m: {"mode": m, "feed_version": VERSION[m], "sha256": HASH[m]}
        for m in ("bus", "metro")}


def leg(mode, route, number):
    return {"mode": mode, "trip_id": "trip-" + str(number), "route_id": route,
            "service_date": "2026-12-25", "from_stop_id": "private_start",
            "to_stop_id": "private_end", "from_sequence": 1, "to_sequence": 5,
            "direction_id": 0, "timing_basis": "schedule_approximate",
            "departure": "2026-12-25T14:15:00+05:30", "arrival": "2026-12-25T14:30:00+05:30"}


def candidate(legs, end):
    return {"legs": legs, "arrival_window": [end, end], "arrival": end,
            "evidence": {l["mode"]: META[l["mode"]].copy() for l in legs},
            "walks": [{"path": [{"lat": 17.45, "lon": 78.43}], "evidence": {"sha256": GRAPH}}]}


def plan(deadline="2026-12-25T15:15:00+05:30"):
    return {"depart_at": "2026-12-25T14:00:00+05:30", "arrive_by": deadline,
            "evidence": copy.deepcopy(META), "walk_graph_sha256": GRAPH,
            "coverage": {"search_truncated": False},
            "journeys": [
                candidate([leg("bus", "R1", 1)], "2026-12-25T14:45:00+05:30"),
                candidate([leg("bus", "R2", 2), leg("metro", "green", 3)], "2026-12-25T15:00:00+05:30"),
                candidate([leg("bus", "R3", 4)], "2026-12-25T15:40:00+05:30"),
            ]}


def wrap(p, c, n, status, *, stamp=NOW, checked=NOW, version=None, count=None):
    l = p["journeys"][c]["legs"][n]
    m = l["mode"]
    v = VERSION[m] if version is None else version
    src = {"status": "fresh", "timestamp": stamp, "version_matches": True, "feed_version": v}
    if m == "bus":
        details = {"vehicle_positions": src.copy(), "trip_updates": src.copy()}
        ann = {"route_id": l["route_id"], "leg_index": 0, "status": status,
               "matched_buses": (0 if status == "no_matched_route_observed" else 2) if count is None else count}
        if status == "provider_stop_skipped_reported":
            ann["board_status"] = "skipped"
        if status == "leg_prediction_available":
            ann.update(board_prediction=NOW+300, alight_prediction=NOW+600)
    else:
        details = {"service_alerts": src.copy(), "upstream": {"status": "fresh", "timestamps": [stamp]}}
        ann = {"route_id": l["route_id"], "leg_index": 0, "status": status,
               "matching_advisories": 1 if status == "relevant_advisory_observed" else 0,
               "effect_counts": {"NO_SERVICE": 1} if status == "relevant_advisory_observed" else {}}
    return {"candidate_index": c, "leg_index": n, "mode": m, "route_id": l["route_id"],
            "static_leg_key": static_leg_key(l),
            "evidence": {"status": status, "mode": m, "static_feed_version": VERSION[m],
                         "static_sha256": HASH[m], "checked_at": checked,
                         "source_details": details, "legs": [ann]}}


class PointDecisionTests(unittest.TestCase):
    def test_schedule_only_no_evidence_ignores_fabricated_rows(self):
        p = plan()
        d = assess_point(p, [wrap(p, 0, 0, "provider_cancellation_reported")],
                         checked_at=NOW, live_requested=False)
        self.assertEqual(d["state"], "schedule_only")
        self.assertEqual(d["recommended_index"], 0)

    def test_fresh_confirmed_cancel_selects_other_deadline_fitting_option(self):
        p = plan()
        d = assess_point(p, [wrap(p, 0, 0, "provider_cancellation_reported"),
                             wrap(p, 1, 0, "no_matched_route_observed")], checked_at=NOW)
        self.assertEqual(d["state"], "alternative_recommended")
        self.assertEqual((d["schedule_best_index"], d["recommended_index"]), (0, 1))
        self.assertFalse(d["candidate_assessments"][1]["disrupted"])
        self.assertIn("not confirmed", d["reason"])

    def test_stale_inconsistent_and_wrong_identity_never_disrupt(self):
        p = plan()
        stale = wrap(p, 0, 0, "provider_cancellation_reported", stamp=NOW-91)
        bad_version = wrap(p, 0, 0, "provider_cancellation_reported", version="other")
        wrong_trip = wrap(p, 0, 0, "provider_cancellation_reported")
        wrong_trip["static_leg_key"] = static_leg_key(p["journeys"][1]["legs"][0])
        missing_hash = wrap(p, 0, 0, "provider_cancellation_reported")
        missing_hash["evidence"]["static_sha256"] = None
        for row in (stale, bad_version, wrong_trip, missing_hash):
            d = assess_point(p, [row], checked_at=NOW)
            self.assertEqual(d["recommended_index"], 0)
            self.assertFalse(d["candidate_assessments"][0]["disrupted"])

    def test_duplicate_conflicting_rows_not_promoted(self):
        p = plan()
        d = assess_point(p, [wrap(p, 0, 0, "provider_cancellation_reported"),
                             wrap(p, 0, 0, "route_observed")], checked_at=NOW)
        self.assertEqual(d["recommended_index"], 0)
        self.assertEqual(d["candidate_assessments"][0]["leg_evidence"][0]["status"], "invalid_or_mismatched")

    def test_all_fitting_disrupted_or_deadline_missed_not_recommended(self):
        p = plan()
        d = assess_point(p, [wrap(p, 0, 0, "provider_cancellation_reported"),
                             wrap(p, 1, 0, "provider_stop_skipped_reported")], checked_at=NOW)
        self.assertEqual(d["state"], "confirmed_disruption_no_feasible_alternative")
        self.assertIsNone(d["recommended_index"])
        p = plan("2026-12-25T14:40:00+05:30")
        d = assess_point(p, [], checked_at=NOW)
        self.assertEqual(d["state"], "deadline_estimated_missed")
        self.assertIsNone(d["recommended_index"])
        self.assertEqual(d["inspection_index"], 0)

    def test_exact_route_association_not_prediction_and_metro_advisory_caution(self):
        p = plan()
        d = assess_point(p, [wrap(p, 0, 0, "route_observed")], checked_at=NOW)
        self.assertEqual(d["state"], "route_observed")
        self.assertIn("not the exact", d["reason"])
        p["journeys"] = [p["journeys"][1]]
        row = wrap(p, 0, 1, "relevant_advisory_observed")
        row["evidence"]["legs"][0]["effect_counts"] = {"SIGNIFICANT_DELAYS": 1}
        d = assess_point(p, [row], checked_at=NOW)
        self.assertEqual(d["state"], "metro_advisory_observed")
        self.assertFalse(d["candidate_assessments"][0]["disrupted"])
        self.assertEqual(d["recommended_index"], 0)

    def test_matching_metro_no_service_distinct_from_exact_trip_cancel(self):
        p = plan()
        p["journeys"] = [p["journeys"][1], p["journeys"][0]]
        p["journeys"][0]["arrival"] = p["journeys"][0]["arrival_window"][0] = p["journeys"][0]["arrival_window"][1] = "2026-12-25T14:35:00+05:30"
        r = wrap(p, 0, 1, "relevant_advisory_observed")
        d = assess_point(p, [r], checked_at=NOW)
        self.assertEqual(d["state"], "alternative_due_to_advisory")
        self.assertEqual(d["recommended_index"], 1)
        self.assertFalse(d["candidate_assessments"][0]["disrupted"])
        self.assertTrue(d["candidate_assessments"][0]["advisory_no_service"])
        self.assertIn("not a verified exact-train cancellation", d["reason"])
        p["journeys"].pop()
        d = assess_point(p, [r], checked_at=NOW)
        self.assertEqual(d["state"], "metro_no_service_advisory_no_feasible_alternative")
        self.assertIsNone(d["recommended_index"])
        memory = build_memory_summary(p, d, NOW, SCOPE)
        self.assertIn("metro_no_service_advisory", memory["evidence_statuses"])
        self.assertEqual(memory["counts"]["advisory_no_service_candidates"], 1)
        self.assertEqual(memory["counts"]["disrupted_candidates"], 0)

    def test_expired_prediction_keeps_only_trip_evidence(self):
        p = plan()
        row = wrap(p, 0, 0, "leg_prediction_available")
        row["evidence"]["legs"][0]["board_prediction"] = NOW-60
        d = assess_point(p, [row], checked_at=NOW)
        self.assertEqual(d["state"], "provider_trip_evidence")
        self.assertEqual(d["candidate_assessments"][0]["leg_evidence"][0]["status"], "provider_matched_trip")
        self.assertNotIn("board_prediction", d["candidate_assessments"][0]["leg_evidence"][0])

    def test_partial_no_route_honest(self):
        p = plan()
        p["journeys"] = []
        p["coverage"]["search_truncated"] = True
        d = assess_point(p, [], checked_at=NOW)
        self.assertEqual(d["state"], "partial_search_no_option")
        self.assertIsNone(d["recommended_index"])
        self.assertIn("other supported routes", d["reason"])

    def test_historical_scope_and_evidence_only_change(self):
        p = plan()
        a = assess_point(p, [wrap(p, 0, 0, "route_observed"),
                             wrap(p, 1, 0, "route_observed")], checked_at=NOW)
        b = assess_point(p, [wrap(p, 0, 0, "route_observed"),
                             wrap(p, 1, 0, "no_matched_route_observed")], checked_at=NOW)
        m = build_memory_summary(p, a, NOW, SCOPE)
        n = build_memory_summary(p, b, NOW, SCOPE)
        delta = compare_memory(m, n)
        self.assertTrue(delta["comparable"])
        self.assertTrue(delta["evidence_changed"])
        self.assertFalse(delta["recommendation_changed"])
        self.assertEqual(delta["previous_route_signature"], [{"mode": "bus", "route_id": "R1"}])
        self.assertEqual(delta["current_route_signature"], delta["previous_route_signature"])
        self.assertEqual(m["route_ids"], ["R1"])
        self.assertNotIn("private_start", repr(m))
        self.assertNotIn("trip-1", repr(m))
        self.assertNotIn("arrival_latest", repr(m))
        other = copy.deepcopy(p)
        other["depart_at"] = "2026-12-26T14:00:00+05:30"
        self.assertFalse(compare_memory(m, build_memory_summary(other, a, NOW, SCOPE))["comparable"])
        self.assertFalse(compare_memory(m, build_memory_summary(p, a, NOW, "e"*64))["comparable"])

    def test_refresh_timestamp_alone_not_change_and_hash_mismatch(self):
        p = plan()
        row = wrap(p, 0, 0, "route_observed")
        a = build_memory_summary(p, assess_point(p, [row], checked_at=NOW), NOW, SCOPE)
        b = copy.deepcopy(a)
        b["source_timestamps"]["vehicle_positions"] += 1
        b["checked_at"] += 1
        self.assertFalse(compare_memory(a, b)["changed"])
        a["counts"].pop("advisory_no_service_candidates", None)
        self.assertFalse(compare_memory(a, b)["changed"])
        b["feed_sha256"]["bus"] = "e"*64
        self.assertFalse(compare_memory(a, b)["comparable"])


if __name__ == "__main__":
    unittest.main()
