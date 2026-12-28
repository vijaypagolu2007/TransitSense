"""Live evidence uses injected source snapshots and a fixed clock; no network."""
import copy
from datetime import datetime, timedelta, timezone
import json
import sqlite3
import unittest

from transitsense.evidence import (LiveEvidence, POSITIONS, UPDATES, METRO_ALERTS, METRO_STATUS)
from transitsense.gtfs import SCHEMA

IST = timezone(timedelta(hours=5, minutes=30))
NOW = int(datetime(2026, 12, 25, 12, tzinfo=IST).timestamp())
VERSION = "fixture-v1"


def snapshot(items, stamp=NOW - 5, version=VERSION):
    return {"header": {"timestamp": str(stamp), "incrementality": "FULL_DATASET",
                       "feedVersion": version}, "entity": items}


def descriptor():
    return {"routeId": "R", "tripId": "T", "startDate": "20261225",
            "startTime": "12:10:00", "directionId": 0}


def pos():
    return {"id": "PRIVATE-VEHICLE-ENTITY", "vehicle": {
        "vehicle": {"id": "PRIVATE-VEHICLE-ID"},
        "position": {"latitude": 17.412345, "longitude": 78.512345},
        "timestamp": NOW - 5, "trip": descriptor()}}


def update():
    return {"id": "PRIVATE-UPDATE-ENTITY", "tripUpdate": {
        "vehicle": {"id": "PRIVATE-VEHICLE-ID"}, "timestamp": NOW - 4, "trip": descriptor(),
        "stopTimeUpdate": [
            {"stopSequence": 1, "stopId": "A", "departure": {"time": NOW + 600}},
            {"stopSequence": 4, "stopId": "B", "arrival": {"time": NOW + 2100}}]}}


def advisory(ident, selectors, start=NOW, end=NOW + 3600):
    return {"id": ident, "alert": {"informedEntity": selectors,
            "activePeriod": [{"start": start, "end": end}],
            "effect": "NO_SERVICE", "headerText": {"translation": [{"text": "PRIVATE-NOTICE-TEXT"}]}}}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)", [
            ("mode", "bus"), ("feed_version", VERSION), ("sha256", "a" * 64)])
        self.conn.executemany("INSERT INTO stops VALUES(?,?,?,?,?,?)", [
            ("A", "Origin", 17.4, 78.4, None, 0),
            ("B", "Destination", 17.5, 78.5, None, 0),
            ("P", "Interchange parent", 17.45, 78.45, None, 1),
            ("X", "Interchange R", 17.45, 78.45, "P", 0),
            ("Y", "Interchange other", 17.45, 78.45, "P", 0)])
        self.conn.execute("INSERT INTO routes VALUES('R','R','Fixture route')")
        self.conn.execute("INSERT INTO trips VALUES('T','R','S','Destination',0)")
        self.conn.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261201','20261231')")
        self.conn.executemany("INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)", [
            ("T", 1, "A", 43800, 43800, 1, 0, 0),
            ("T", 2, "X", 44400, 44400, 1, 0, 0),
            ("T", 3, "A", 45000, 45000, 1, 0, 0),
            ("T", 4, "B", 45300, 45300, 1, 0, 0)])
        self.leg = {"trip_id": "T", "route_id": "R", "direction_id": 0,
                    "from_stop_id": "A", "to_stop_id": "B", "from_sequence": 1, "to_sequence": 4,
                    "service_date": "2026-12-25",
                    "departure": "2026-12-25T12:10:00+05:30",
                    "arrival": "2026-12-25T12:35:00+05:30"}
        self.itinerary = {"legs": [self.leg], "evidence": {"feed_version": VERSION, "sha256": "a" * 64}}
        self.calls = []

    def tearDown(self):
        self.conn.close()

    def engine(self, payloads):
        def fetch(url):
            self.calls.append(url)
            value = payloads[url]
            if isinstance(value, Exception):
                raise value
            return value
        return LiveEvidence(fetch, lambda: NOW)

    def bus(self, positions=None, updates=None):
        p = snapshot([pos()]) if positions is None else positions
        u = snapshot([update()]) if updates is None else updates
        return self.engine({POSITIONS: p, UPDATES: u}).check("bus", self.itinerary, self.conn)

    def metro(self, items, status_source=None, version=VERSION):
        self.conn.execute("UPDATE metadata SET value='metro' WHERE key='mode'")
        status = {"network": "hyderabad", "ok": True, "feed_time": NOW - 5,
                  "sources": [{"ok": True, "fetched_at": NOW - 5}],
                  "alerts": len(items)} if status_source is None else status_source
        return self.engine({METRO_STATUS: status, METRO_ALERTS: snapshot(items, version=version)}
                           ).check("metro", self.itinerary, self.conn)

    def test_exact_dated_sequence_and_cached_snapshot(self):
        before = copy.deepcopy(self.itinerary)
        checker = self.engine({POSITIONS: snapshot([pos()]), UPDATES: snapshot([update()])})
        first = checker.check("bus", self.itinerary, self.conn)
        second = checker.check("bus", self.itinerary, self.conn)
        self.assertEqual(first, second)
        self.assertEqual(self.calls, [POSITIONS, UPDATES])
        self.assertEqual(first["status"], "leg_prediction_available")
        self.assertEqual(first["legs"][0]["board_prediction"], NOW + 600)
        self.assertEqual(first["legs"][0]["alight_prediction"], NOW + 2100)
        self.assertEqual(self.itinerary, before)
        serialized = json.dumps(first)
        self.assertNotIn("PRIVATE-", serialized)
        self.assertNotIn("17.412345", serialized)
        self.assertNotIn("trip_id", first["legs"][0])

    def test_route_only_when_date_missing(self):
        vehicle = pos()
        del vehicle["vehicle"]["trip"]["startDate"]
        r = self.bus(positions=snapshot([vehicle]))
        self.assertEqual(r["status"], "route_observed")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_wrong_service_date_is_route_only(self):
        u = update()
        u["tripUpdate"]["trip"]["startDate"] = "20261224"
        self.assertEqual(self.bus(updates=snapshot([u]))["status"], "route_observed")

    def test_individual_positions_must_be_fresh(self):
        vehicle = pos()
        vehicle["vehicle"]["timestamp"] = NOW - 91
        r = self.bus(positions=snapshot([vehicle]))
        self.assertEqual(r["status"], "no_matched_route_observed")
        self.assertEqual(r["legs"][0]["matched_buses"], 0)
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_individual_predictions_must_be_fresh(self):
        u = update()
        u["tripUpdate"]["timestamp"] = NOW - 91
        r = self.bus(updates=snapshot([u]))
        self.assertEqual(r["status"], "route_observed")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_stale_header_is_unknown(self):
        r = self.bus(positions=snapshot([pos()], stamp=NOW - 91))
        self.assertEqual(r["status"], "unknown_source")
        self.assertIsNone(r["legs"][0]["matched_buses"])

    def test_mismatched_version_forbids_route_evidence(self):
        r = self.bus(positions=snapshot([pos()], version="different"))
        self.assertEqual(r["status"], "source_version_mismatch")
        self.assertIsNone(r["legs"][0]["matched_buses"])

    def test_mismatched_update_version_keeps_route_only(self):
        self.assertEqual(self.bus(updates=snapshot([update()], version="different"))["status"],
                         "route_observed")

    def test_trip_cancellation_forbids_predictions(self):
        u = update()
        u["tripUpdate"]["trip"]["scheduleRelationship"] = "CANCELED"
        r = self.bus(updates=snapshot([u]))
        self.assertEqual(r["status"], "provider_cancellation_reported")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_stop_skip_forbids_predictions(self):
        u = update()
        u["tripUpdate"]["stopTimeUpdate"][1]["scheduleRelationship"] = "SKIPPED"
        r = self.bus(updates=snapshot([u]))
        self.assertEqual(r["status"], "provider_stop_skipped_reported")
        self.assertIsNone(r["legs"][0]["alight_prediction"])

    def test_repeated_stop_without_sequence_is_ambiguous(self):
        u = update()
        del u["tripUpdate"]["stopTimeUpdate"][0]["stopSequence"]
        r = self.bus(updates=snapshot([u]))
        self.assertEqual(r["status"], "provider_matched_trip")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_conflicting_updates_do_not_choose_arbitrarily(self):
        u = update()
        u["tripUpdate"]["stopTimeUpdate"][0]["departure"]["time"] += 60
        r = self.bus(updates=snapshot([update(), u]))
        self.assertEqual(r["status"], "route_observed")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_frequency_trips_do_not_claim_exact_instance(self):
        self.conn.execute("INSERT INTO frequencies VALUES('T',43800,50000,600,0)")
        r = self.bus()
        self.assertEqual(r["status"], "route_observed")
        self.assertIsNone(r["legs"][0]["board_prediction"])

    def test_invalid_indexed_leg_calls_no_sources(self):
        self.leg["to_sequence"] = 99
        r = self.bus()
        self.assertEqual(r["status"], "invalid_index_or_itinerary")
        self.assertFalse(self.calls)

    def test_source_error_redacted(self):
        r = self.engine({POSITIONS: RuntimeError("PRIVATE-ERROR"), UPDATES: snapshot([])}
                        ).check("bus", self.itinerary, self.conn)
        self.assertEqual(r["status"], "unknown_source")
        self.assertNotIn("PRIVATE-ERROR", json.dumps(r))

    def test_metro_scope_and_time_use_indexed_intermediate_parents(self):
        items = [advisory("PRIVATE-ID-1", [{"routeId": "R", "stopId": "P"}]),
                 advisory("PRIVATE-ID-2", [{"routeId": "OTHER", "stopId": "P"}]),
                 advisory("PRIVATE-ID-3", [{"routeId": "R", "stopId": "Y"}]),
                 advisory("PRIVATE-ID-4", [{"routeId": "R"}], NOW - 500, NOW - 1)]
        r = self.metro(items)
        self.assertEqual(r["status"], "relevant_advisory_observed")
        self.assertEqual(r["legs"][0]["matching_advisories"], 1)
        self.assertEqual(r["legs"][0]["effect_counts"], {"NO_SERVICE": 1})
        self.assertNotIn("PRIVATE-", json.dumps(r))

    def test_metro_fresh_file_stale_upstream_is_unknown(self):
        status = {"network": "hyderabad", "ok": True, "feed_time": NOW - 5,
                  "written": NOW, "sources": [{"ok": True, "fetched_at": NOW - 601}], "alerts": 0}
        r = self.metro([], status)
        self.assertEqual(r["status"], "unknown_upstream_freshness")
        self.assertIsNone(r["legs"][0]["matching_advisories"])

    def test_metro_no_matching_notice_not_normal_operation(self):
        r = self.metro([])
        self.assertEqual(r["status"], "no_relevant_advisory_observed")
        self.assertIn("not proof of normal operation", r["limitation"])

    def test_metro_malformed_selector_unknown(self):
        r = self.metro([advisory("malformed", [{"stopId": []}])])
        self.assertEqual(r["status"], "unknown_advisory_scope")
        self.assertEqual(r["legs"][0]["unresolved_advisories"], 1)

    def test_metro_conflicting_duplicate_unknown(self):
        r = self.metro([advisory("same", [{"routeId": "R"}]),
                        advisory("same", [{"routeId": "OTHER"}])])
        self.assertEqual(r["status"], "unknown_advisory_scope")

    def test_metro_different_static_version_unknown(self):
        self.assertEqual(self.metro([], version="different")["status"], "source_version_mismatch")


if __name__ == "__main__":
    unittest.main()
