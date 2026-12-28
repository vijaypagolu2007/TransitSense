"""Local map observations: deterministic fixtures, no provider requests."""
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from transitsense import map_snapshot as m
from transitsense.gtfs import SCHEMA


NOW = 1_798_000_000
VERSION = "fixture-v1"


def pos(key="A", route="R", stamp=NOW - 5, lat=17.4, lon=78.5):
    v = {"id": "PRIVATE-ENTITY-" + key,
         "vehicle": {"vehicle": {"id": "PRIVATE-BUS-" + key},
                     "position": {"latitude": lat, "longitude": lon, "bearing": 91},
                     "timestamp": stamp, "speed": 1,
                     "trip": {"routeId": route, "tripId": "PRIVATE-TRIP-" + key,
                              "startDate": "20261225"}}}
    return v


def body(rows, stamp=NOW - 5, version=VERSION):
    return {"header": {"timestamp": stamp, "feedVersion": version,
                       "incrementality": "FULL_DATASET"},
            "entity": rows}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)",
                              [("mode", "bus"), ("feed_version", VERSION)])
        self.conn.executemany("INSERT INTO routes VALUES (?,?,?)",
                              [("R", "route 1", "route 1"), ("S", "route 2", "route 2")])
        self.calls = []

    def run_snapshot(self, rows=(), *, feed=None, status=None, routes=None, index=True):
        if feed is None:
            feed = body(list(rows))
        if status is None:
            status = {"ok": True, "feed_time": NOW - 5}
        def fetch(url):
            self.calls.append(url)
            result = {m.BUS_STATUS: status, m.POSITIONS: feed}[url]
            if isinstance(result, Exception):
                raise result
            return result
        return m.snapshot(fetch, NOW, self.conn if index else None,
                          ["R"] if routes is None else routes)

    def assert_unavailable(self, response):
        self.assertEqual(response["status"], "stale_or_unavailable")
        for key in ("observed_count", "unknown_route_count", "matched_route_count",
                    "other_indexed_route_count"):
            self.assertIsNone(response[key])
        self.assertEqual(response["observations"], [])
        self.assertEqual(response["route_catalog"], {})
        self.assertEqual(response["displayed_count"], 0)

    def test_route_associations_and_data_minimization(self):
        rows = [pos("A", "R"), pos("B", "S"), pos("C", "not indexed"),
                pos("D", None), pos("E", "R", NOW - 25)]
        raw = body(rows)
        before = deepcopy(raw)
        r = self.run_snapshot(feed=raw)
        self.assertEqual(raw, before)
        self.assertEqual(r["status"], "fresh_observations")
        self.assertEqual(self.calls, [m.BUS_STATUS, m.POSITIONS])
        self.assertTrue(r["static_version_match"])
        self.assertEqual(r["observed_count"], 5)
        self.assertEqual(r["matched_route_count"], 2)
        self.assertEqual(r["other_indexed_route_count"], 1)
        self.assertEqual(r["unknown_route_count"], 2)
        self.assertEqual(r["displayed_count"], 5)
        self.assertFalse(r["truncated"])
        self.assertEqual(r["observations"][0],
                         {"lat": 17.4, "lon": 78.5, "age_seconds": 5,
                          "association": "selected_route", "route_id": "R"})
        for row in r["observations"]:
            self.assertLessEqual(set(row), {"lat", "lon", "age_seconds", "association", "route_id"})
            if row["association"] == "route_unknown":
                self.assertNotIn("route_id", row)
        self.assertEqual(r["route_catalog"], {"R":{"route_number":"route 1","route_name":"route 1"},"S":{"route_number":"route 2","route_name":"route 2"}})
        self.assertNotIn("PRIVATE-", json.dumps(r))
        self.assertNotIn("bearing", json.dumps(r))
        self.assertNotIn("not indexed", json.dumps(r))

    def test_fresh_empty_is_unknown_not_service_absence(self):
        r = self.run_snapshot()
        self.assertEqual(r["status"], "fresh_observations")
        self.assertEqual(r["observed_count"], 0)
        self.assertEqual(r["matched_route_count"], 0)
        self.assertIn("service remains unknown", r["reason"])

    def test_stale_or_bad_status_gates_position_fetch(self):
        for status in ({}, {"ok": False, "feed_time": NOW},
                       {"ok": True, "feed_time": NOW - 91},
                       {"ok": True, "feed_time": NOW + 31},
                       {"ok": True, "feed_time": True},
                       {"ok": 1, "feed_time": NOW}, RuntimeError("PRIVATE-RAW")):
            with self.subTest(status=status):
                self.calls = []
                r = self.run_snapshot([pos()], status=status)
                self.assert_unavailable(r)
                self.assertEqual(self.calls, [m.BUS_STATUS])
                self.assertNotIn("PRIVATE-RAW", json.dumps(r))

    def test_bad_header_and_unsynchronized_status(self):
        for feed in (body([pos()], stamp=NOW - 91), body([pos()], stamp=NOW + 31),
                     body([pos()], stamp=NOW - 45), {"header": {}},
                     {"header": {"timestamp": NOW, "incrementality": "DIFFERENTIAL"},
                      "entity": [pos()]},
                     {"header": {"timestamp": NOW}, "entity": {}},
                     {"header": {"timestamp": NOW}}, RuntimeError("PRIVATE-RAW")):
            with self.subTest(feed=feed):
                r = self.run_snapshot(feed=feed)
                self.assert_unavailable(r)
                self.assertNotIn("PRIVATE-RAW", json.dumps(r))

    def test_geographic_and_entity_freshness_screen(self):
        invalid = [None, 7, {}, pos("outside_lat", lat=17.71),
                   pos("outside_lon", lon=78.1), pos("old", stamp=NOW - 91),
                   pos("future", stamp=NOW + 31), pos("bool", lat=True),
                   pos("nan", lat=float("nan")), pos("inf", lon=float("inf")),
                   pos("deleted"), pos("noidentity")]
        invalid[-2]["isDeleted"] = True
        invalid[-1].pop("id")
        invalid[-1]["vehicle"].pop("vehicle")
        r = self.run_snapshot(invalid + [pos("fresh"), pos("skew", stamp=NOW + 30)])
        self.assertEqual(r["observed_count"], 2)
        self.assertEqual(r["matched_route_count"], 2)
        self.assertEqual({x["age_seconds"] for x in r["observations"]}, {5, -30})

    def test_duplicate_conflicts_drop_identity(self):
        same = pos("identical")
        conflict = pos("conflict")
        second = deepcopy(conflict)
        second["vehicle"]["position"]["latitude"] = 17.5
        route_conflict = pos("routeconflict")
        altered = deepcopy(route_conflict)
        altered["vehicle"]["trip"]["routeId"] = "S"
        r = self.run_snapshot([same, deepcopy(same), conflict, second,
                               route_conflict, altered])
        self.assertEqual(r["observed_count"], 1)
        self.assertEqual(r["matched_route_count"], 1)
        self.assertNotIn("identical", json.dumps(r))

    def test_duplicate_missing_embedded_id_and_conflicting_alias(self):
        a = pos("a")
        b = deepcopy(a)
        b["vehicle"].pop("vehicle")
        c = pos("c")
        duplicate = deepcopy(c)
        duplicate["vehicle"]["vehicle"]["id"] = "PRIVATE-other"
        r = self.run_snapshot([a, b, c, duplicate])
        self.assertEqual(r["observed_count"], 1)
        self.assertEqual(r["matched_route_count"], 1)
        self.assertNotIn("PRIVATE-", json.dumps(r))

    def test_slow_fetch_revalidates_at_completion(self):
        def fetch(url):
            return {m.BUS_STATUS: {"ok": True, "feed_time": NOW - 5},
                    m.POSITIONS: body([pos()])}[url]
        r = m.snapshot(fetch, NOW, self.conn, ["R"], clock=lambda: NOW + 86)
        self.assert_unavailable(r)
        self.assertEqual(r["checked_at"], NOW + 86)
        self.assertEqual(r["age_seconds"], 91)

    def test_missing_or_mismatched_version_no_association(self):
        for version, index, expected in (("other", True, False),
                                         (None, True, None),
                                         (VERSION, False, None),
                                         ("https://internal/secret", True, None)):
            with self.subTest(version=version, index=index):
                r = self.run_snapshot(feed=body([pos()], version=version), index=index)
                self.assertEqual(r["status"], "fresh_observations")
                self.assertEqual(r["static_version_match"], expected)
                self.assertEqual(r["unknown_route_count"], 1)
                self.assertEqual(r["matched_route_count"], 0)
                self.assertNotIn("route_id", r["observations"][0])
                self.assertNotIn("https://internal", json.dumps(r))
        self.conn.execute("UPDATE metadata SET value='metro' WHERE key='mode'")
        r = self.run_snapshot([pos()])
        self.assertIsNone(r["static_version_match"])
        self.assertEqual(r["unknown_route_count"], 1)

    def test_non_scheduled_descriptor_is_unknown(self):
        rows = [pos("A"), pos("B"), pos("C"), pos("D")]
        rows[0]["vehicle"]["trip"]["scheduleRelationship"] = "CANCELED"
        rows[1]["vehicle"]["trip"]["scheduleRelationship"] = True
        rows[2]["vehicle"]["trip"]["scheduleRelationship"] = {"a": 1}
        rows[3]["vehicle"]["trip"]["scheduleRelationship"] = "UNSCHEDULED"
        r = self.run_snapshot(rows)
        self.assertEqual(r["observed_count"], 4)
        self.assertEqual(r["unknown_route_count"], 4)

    def test_display_cap_prioritizes_selected_routes(self):
        with patch.object(m, "MAX_MARKERS", 2):
            r = self.run_snapshot([pos("a", None), pos("b", "S"),
                                   pos("c", "R", NOW - 5),
                                   pos("d", "R", NOW - 20)])
        self.assertEqual(r["observed_count"], 4)
        self.assertEqual(r["matched_route_count"], 2)
        self.assertEqual(r["displayed_count"], 2)
        self.assertTrue(r["truncated"])
        self.assertTrue(all(p["association"] == "selected_route" for p in r["observations"]))
        self.assertIn("limited to 2", r["reason"])

    def test_bounds_on_provider_rows_and_metro_unsupported(self):
        with patch.object(m, "MAX_ENTITIES", 1):
            self.assert_unavailable(self.run_snapshot([pos(), pos("second")]))
        r = m.unsupported(NOW)
        self.assertEqual(r["status"], "not_supported")
        self.assertEqual(r["observations"], [])
        self.assertIsNone(r["source"])
        self.assertIn("no verified live train positions", r["reason"])


if __name__ == "__main__":
    unittest.main()
