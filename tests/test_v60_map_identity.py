"""V6 exact indexed-trip route association (offline; no requests)."""
from copy import deepcopy
import json
import sqlite3
import unittest

from transitsense import map_snapshot as m
from transitsense.gtfs import SCHEMA

NOW = 1_798_000_000
VERSION = "v6-fixture"
PRIVATE_TRIP = "PRIVATE-TRIP-K"
OTHER_TRIP = "PRIVATE-TRIP-L"
PRIVATE_PREFIX = "PRIVATE-"


def pos(key="A", *, route=None, trip=PRIVATE_TRIP, relationship=None, stamp=NOW-4):
    d = {"routeId": route, "tripId": trip, "scheduleRelationship": relationship}
    return {"id": "PRIVATE-ENTITY-" + key, "vehicle": {
        "vehicle": {"id": "PRIVATE-VEHICLE-" + key},
        "timestamp": stamp, "position": {"latitude": 17.4, "longitude": 78.5},
        "trip": d}}


class V6MapIdentityTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)", [
            ("mode", "bus"), ("feed_version", VERSION)])
        self.conn.executemany("INSERT INTO routes VALUES (?,?,?)", [
            ("R", "Route 1", "Route 1"), ("S", "Route 2", "Route 2")])
        self.conn.executemany("INSERT INTO trips VALUES (?,?,?,?,?)", [
            (PRIVATE_TRIP, "R", "svc", "", 0),
            (OTHER_TRIP, "S", "svc", "", 0)])
        self.calls = []

    def snapshot(self, rows, *, version=VERSION, status=None, clock=None):
        if status is None:
            status = {"ok": True, "feed_time": NOW - 4}
        feed = {"header": {"timestamp": NOW - 4, "feedVersion": version},
                "entity": rows}
        def fetch(url):
            self.calls.append(url)
            return {m.BUS_STATUS: status, m.POSITIONS: feed}[url]
        return m.snapshot(fetch, NOW, self.conn, ["R"], clock=clock)

    def assert_counts(self, r, reported_route, indexed_trip_route, unknown):
        self.assertEqual(r["status"], "fresh_observations")
        self.assertEqual(r["route_identity_counts"], {
            "reported_route": reported_route,
            "indexed_trip_route": indexed_trip_route, "unknown": unknown})
        self.assertEqual(sum(r["route_identity_counts"].values()), r["observed_count"])
        self.assertEqual(r["unknown_route_count"], unknown)
        self.assertEqual(r["matched_route_count"] + r["other_indexed_route_count"],
                         reported_route + indexed_trip_route)
        self.assertNotIn(PRIVATE_PREFIX, json.dumps(r))

    def test_missing_route_exact_trip_unique_index(self):
        r = self.snapshot([pos("fallback"), pos("reported", route="R"),
                           pos("other", trip=OTHER_TRIP),
                           pos("unknown", trip="PRIVATE-OUTSIDE")])
        self.assert_counts(r, 1, 2, 1)
        self.assertEqual(r["matched_route_count"], 2)
        self.assertEqual(r["other_indexed_route_count"], 1)
        self.assertEqual(set(r["route_catalog"]), {"R", "S"})
        self.assertEqual(self.calls, [m.BUS_STATUS, m.POSITIONS])
        self.assertTrue(all(set(p) <= {"lat", "lon", "age_seconds", "association", "route_id"}
                            for p in r["observations"]))
        self.assertIn("source_health", r)

    def test_exact_trip_id_is_not_case_or_fuzzy_matched(self):
        r = self.snapshot([pos("case", trip=PRIVATE_TRIP.lower()),
                           pos("spaces", trip=PRIVATE_TRIP + " ")])
        self.assert_counts(r, 0, 0, 2)

    def test_claimed_route_and_static_trip_conflict_both_directions(self):
        r = self.snapshot([pos("conflict", route="S"),
                           pos("unknown_route", route="PRIVATE-OUTSIDE"),
                           pos("consistent", route="S", trip=OTHER_TRIP)])
        self.assert_counts(r, 1, 0, 2)
        self.assertEqual(r["matched_route_count"], 0)
        self.assertEqual(r["other_indexed_route_count"], 1)

    def test_explicit_known_route_with_trip_outside_index_stays_route_only(self):
        r = self.snapshot([pos(route="R", trip="PRIVATE-OUTSIDE")])
        self.assert_counts(r, 1, 0, 0)

    def test_malformed_populated_ids_and_relationships_never_promote(self):
        rows = []
        for i, bad in enumerate(("", True, 42, [], {}, "R\n", "x"*257)):
            rows.append(pos("route-" + str(i), route=bad))
            rows.append(pos("trip-" + str(i), route="R", trip=bad))
        for i, bad in enumerate((True, False, 0.0, "CANCELED", "UNSCHEDULED", [])):
            rows.append(pos("relation-" + str(i), route="R", relationship=bad))
        r = self.snapshot(rows)
        self.assert_counts(r, 0, 0, len(rows))

    def test_version_mismatch_and_missing_gate_fallback_and_claimed_route(self):
        for version in ("different", None):
            with self.subTest(version=version):
                r = self.snapshot([pos("trip"), pos("route", route="R")], version=version)
                self.assert_counts(r, 0, 0, 2)
                self.assertEqual(r["route_catalog"], {})

    def test_same_route_different_trip_duplicate_is_excluded_in_any_order(self):
        first = pos("a", route="R")
        second = deepcopy(first)
        second["vehicle"]["trip"]["tripId"] = "PRIVATE-SECOND"
        for rows in ([first, second], [second, first]):
            self.assert_counts(self.snapshot(rows), 0, 0, 0)

    def test_duplicate_date_and_direction_conflicts_excluded(self):
        for field, a, b in (("startDate", "20261225", "20261226"),
                            ("startTime", "10:00:00", "10:10:00"),
                            ("directionId", 0, 1)):
            row = pos()
            row["vehicle"]["trip"][field] = a
            second = deepcopy(row)
            second["vehicle"]["trip"][field] = b
            self.assert_counts(self.snapshot([row, second]), 0, 0, 0)

    def test_alias_dedup_safe_and_identifier_namespaces_separate(self):
        first = pos("a")
        alias = deepcopy(first)
        alias["vehicle"].pop("vehicle")
        unrelated = pos("b")
        unrelated["vehicle"].pop("vehicle")
        unrelated["id"] = first["vehicle"]["vehicle"]["id"]
        r = self.snapshot([first, alias, unrelated])
        self.assert_counts(r, 0, 2, 0)
        conflict = deepcopy(first)
        conflict["vehicle"]["vehicle"]["id"] = "PRIVATE-VEHICLE-DIFFERENT"
        self.assert_counts(self.snapshot([first, conflict]), 0, 0, 0)

    def test_duplicate_same_route_different_trip_is_rejected_even_without_index(self):
        row = pos(route="R")
        duplicate = deepcopy(row)
        duplicate["vehicle"]["trip"]["tripId"] = OTHER_TRIP
        r = self.snapshot([row, duplicate], version=None)
        self.assert_counts(r, 0, 0, 0)

    def test_ambiguous_and_malformed_static_trip_rows_never_promote(self):
        self.conn.execute("DROP TABLE trips")
        self.conn.execute("CREATE TABLE trips (trip_id TEXT, route_id TEXT)")
        self.conn.executemany("INSERT INTO trips VALUES (?,?)", [
            (PRIVATE_TRIP, "R"), (PRIVATE_TRIP, "R"), (OTHER_TRIP, "private-invalid")])
        self.assert_counts(self.snapshot([pos("a"), pos("b", route="R"),
                                          pos("c", route="S", trip=OTHER_TRIP)]), 0, 0, 3)

    def test_lookup_failure_fails_closed_for_trip_claim_but_preserves_route_only(self):
        self.conn.execute("DROP TABLE trips")
        r = self.snapshot([pos("trip"), pos("both", route="R"),
                           pos("only", route="R", trip=None)])
        self.assert_counts(r, 1, 0, 2)

    def test_batch_parameterization_and_dense_snapshot_paths(self):
        trips = [f"PRIVATE-TRIP-{i}" for i in range(510)]
        trips[-1] = "PRIVATE-TRIP-' ; DROP TABLE trips;--"
        self.conn.executemany("INSERT INTO trips VALUES (?,?,?,?,?)", [
            (tid, "R", "svc", "", 0) for tid in trips])
        rows = [pos(str(i), trip=tid) for i, tid in enumerate(trips)]
        before = deepcopy(rows)
        self.assert_counts(self.snapshot(rows), 0, len(rows), 0)
        self.assertEqual(rows, before)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM trips").fetchone()[0], 512)

    def test_stale_position_and_clock_recheck_never_promote(self):
        r = self.snapshot([pos("stale", stamp=NOW - 91), pos("fresh")])
        self.assert_counts(r, 0, 1, 0)
        r = self.snapshot([pos()], clock=lambda: NOW + 91)
        self.assertEqual(r["status"], "stale_or_unavailable")
        self.assertEqual(r["observations"], [])
        self.assertEqual(r["source_health"]["provider"]["state"], "stale")
        self.assertEqual(r["source_health"]["positions"]["state"], "provider_rejected")

    def test_status_generated_and_noncanonical_timestamps_gate_markers(self):
        for status in ({"ok": True, "feed_time": float(NOW)},
                       {"ok": True, "feed_time": str(NOW) + ".0"},
                       {"ok": True, "feed_time": NOW, "generated": NOW - 91}):
            with self.subTest(status=status):
                self.calls.clear()
                r = self.snapshot([pos()], status=status)
                self.assertEqual(self.calls, [m.BUS_STATUS])
                self.assertEqual(r["observations"], [])
                self.assertEqual(r["status"], "stale_or_unavailable")
        rows = [pos("float", stamp=float(NOW)), pos("exp", stamp=str(NOW) + ".0"),
                pos("decimal", stamp=str(NOW))]
        r = self.snapshot(rows)
        self.assert_counts(r, 0, 1, 0)
        self.assertEqual(r["source_health"]["positions"]["entity_counts"]["fresh"], 1)

    def test_status_static_version_conflict_blocks_route_promotion(self):
        r = self.snapshot([pos()], status={"ok": True, "feed_time": NOW,
                                           "static_feed_version": "other"})
        self.assert_counts(r, 0, 0, 1)
        self.assertFalse(r["static_version_match"])
        self.assertEqual(r["source_health"]["positions"]["state"], "version_mismatch")
        self.assertNotIn("route_id", r["observations"][0])

    def test_unhealthy_status_never_fetches_positions(self):
        r = self.snapshot([pos()], status={"ok": False, "feed_time": NOW})
        self.assertEqual(self.calls, [m.BUS_STATUS])
        self.assertEqual(r["observations"], [])
        self.assertEqual(r["source_health"]["positions"]["state"], "not_requested")


if __name__ == "__main__":
    unittest.main()
