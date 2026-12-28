import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from transitsense.commutes import (
    save_commute, get_commute, list_commutes, forget_commute,
    get_commute_observation, record_commute_observation,
)
from transitsense import memory


class CommuteMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "nested" / "memory.sqlite3"

    def save(self, name="college", **kwargs):
        values = dict(mode="bus", origin_id="001", destination_id="002",
                      depart_time="08:10", arrive_by="09:00", max_transfers=1)
        values.update(kwargs)
        return save_commute(self.db, name, **values)

    def record(self, **kwargs):
        report = dict(status="route_observed", matched_buses=3, feed_timestamp=1000,
                      static_feed_version="version-1", route_id="raw-route",
                      trip_id="raw-trip", vehicle_id="raw-vehicle",
                      future_arrivals=[1020], position={"latitude": 17.5},
                      raw_notice="do not store this", source="raw-source")
        report.update(kwargs)
        return record_commute_observation(self.db, "college", report, 1010)

    def test_no_memory_reads_do_not_create_a_file(self):
        self.assertIsNone(get_commute(self.db, "college"))
        self.assertEqual(list_commutes(self.db), [])
        self.assertFalse(forget_commute(self.db, "college"))
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.assertFalse(self.record()["changed"])
        self.assertFalse(self.db.exists())

    def test_existing_legacy_db_reads_do_not_create_new_tables(self):
        with closing(memory.connect(self.db)) as conn:
            memory.save(conn, "old", "legacy-route")
        before = self.db.read_bytes()
        self.assertIsNone(get_commute(self.db, "college"))
        self.assertEqual(list_commutes(self.db), [])
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.assertEqual(self.db.read_bytes(), before)
        with closing(sqlite3.connect(self.db)) as conn:
            names = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertEqual(names, {"journeys", "obs", "history"})

    def test_save_read_list_and_replace(self):
        saved = self.save(" College ")
        self.assertEqual(saved, {
            "name": "College", "mode": "bus", "origin_id": "001",
            "destination_id": "002", "depart_time": "08:10", "arrive_by": "09:00",
            "max_transfers": 1,
        })
        self.assertEqual(get_commute(self.db, "College"), saved)
        self.assertIsNone(get_commute(self.db, "college"))
        self.save("Evening", mode="metro", origin_id="X:Y",
                  destination_id="Z-1", depart_time="23:55", arrive_by="00:15")
        self.assertEqual([r["name"] for r in list_commutes(self.db)], ["College", "Evening"])
        self.save("College", depart_time="07:45", arrive_by=None, max_transfers=0)
        self.assertEqual(get_commute(self.db, "College")["depart_time"], "07:45")
        self.assertIsNone(get_commute(self.db, "College")["arrive_by"])
        self.assertEqual(len(list_commutes(self.db)), 2)

    def test_input_validation_does_not_write(self):
        bad = [
            {"mode": "BUS"}, {"mode": []}, {"origin_id": ""},
            {"origin_id": " 001"}, {"destination_id": "002\n"},
            {"origin_id": 1}, {"destination_id": "001"},
            {"origin_id": "x" * 257}, {"origin_id": "some id"},
            {"depart_time": "8:10"}, {"depart_time": "24:00"},
            {"arrive_by": "08:60"}, {"arrive_by": True},
            {"depart_time": "08:10+05:30"}, {"arrive_by": ""},
            {"max_transfers": 2}, {"max_transfers": True},
            {"max_transfers": 1.0}, {"max_transfers": "1"},
        ]
        for values in bad:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    self.save(**values)
        for name in ("", "   ", "a\nb", "a\x00b", "x" * 101, 5):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.save(name)
        self.assertFalse(self.db.exists())

    def test_optional_times_and_exact_ids(self):
        saved = self.save(mode="metro", origin_id="A:N", destination_id="B_S",
                          depart_time=None, arrive_by=None)
        self.assertIsNone(saved["depart_time"])
        self.assertIsNone(saved["arrive_by"])
        self.assertEqual(saved["origin_id"], "A:N")
        self.assertEqual(saved["destination_id"], "B_S")

    def test_sql_parameters_keep_names_literal(self):
        name = "A'); DROP TABLE commutes; --"
        self.save(name)
        self.assertEqual(get_commute(self.db, name)["name"], name)
        self.assertTrue(forget_commute(self.db, name))
        self.assertFalse(forget_commute(self.db, name))

    def test_legacy_memory_untouched(self):
        with closing(memory.connect(self.db)) as conn:
            memory.save(conn, "college", "legacy-route", "legacy-stop")
            memory.record(conn, "college", {
                "status": "route_observed", "route_id": "legacy-route",
                "stop_id": "legacy-stop", "matched_buses": 2,
                "arrival_status": "estimated", "feed_timestamp": 100,
            })
        self.save()
        self.record()
        self.assertTrue(forget_commute(self.db, "college"))
        with closing(memory.connect(self.db)) as conn:
            self.assertEqual(memory.load(conn, "college"), {
                "name": "college", "route_id": "legacy-route", "stop_id": "legacy-stop",
            })
            self.assertEqual(len(memory.history(conn, "college")), 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM obs").fetchone()[0], 1)

    def test_only_allowlisted_aggregate_written(self):
        self.save()
        self.assertTrue(self.record()["changed"])
        expected = {
            "checked_at": 1010, "observed_at": 1000,
            "summary": {"status": "route_observed", "matched_buses": 3,
                        "static_feed_version": "version-1"},
        }
        self.assertEqual(get_commute_observation(self.db, "college"), expected)
        with closing(sqlite3.connect(self.db)) as conn:
            stored = conn.execute("SELECT summary FROM commute_observations").fetchone()[0]
            self.assertEqual(json.loads(stored), expected["summary"])
            for private in ("raw-route", "raw-trip", "raw-vehicle", "latitude",
                            "raw-source", "1020", "do not store this"):
                self.assertNotIn(private, stored)

    def test_stale_unknown_out_of_order_and_repeated_reports(self):
        self.save()
        self.assertTrue(self.record()["changed"])
        old = get_commute_observation(self.db, "college")
        for overrides in (
            {"status": "unknown"}, {"matched_buses": 0}, {"matched_buses": True},
            {"matched_buses": "3"}, {"feed_timestamp": 900},
            {"feed_timestamp": 1011}, {"feed_timestamp": True},
            {"feed_timestamp": 999}, {"matched_buses": 4},
        ):
            with self.subTest(overrides=overrides):
                self.assertFalse(self.record(**overrides)["changed"])
                self.assertEqual(get_commute_observation(self.db, "college"), old)
        report = {"status": "route_observed", "matched_buses": 3,
                  "feed_timestamp": 1020, "static_feed_version": "version-1"}
        self.assertFalse(record_commute_observation(self.db, "college", report, 1030)["changed"])
        self.assertEqual(get_commute_observation(self.db, "college")["observed_at"], 1020)
        report.update(matched_buses=4, feed_timestamp=1040)
        self.assertTrue(record_commute_observation(self.db, "college", report, 1050)["changed"])
        self.assertEqual(get_commute_observation(self.db, "college")["summary"]["matched_buses"], 4)
        with self.assertRaises(ValueError):
            record_commute_observation(self.db, "college", report, True)

    def test_route_or_version_scope_change_is_not_count_comparison(self):
        self.save()
        initial = {"status": "route_observed", "matched_buses": 2,
                   "feed_timestamp": 1000, "static_feed_version": "v1",
                   "static_route_id": "route-A", "route_id": "raw-route"}
        result = record_commute_observation(self.db, "college", initial, 1010)
        self.assertTrue(result["changed"])
        self.assertFalse(result["scope_changed"])
        stored = get_commute_observation(self.db, "college")["summary"]
        self.assertEqual(stored["static_route_id"], "route-A")
        self.assertNotIn("route_id", stored)
        changed_route = dict(initial, static_route_id="route-B", feed_timestamp=1020)
        result = record_commute_observation(self.db, "college", changed_route, 1030)
        self.assertTrue(result["changed"])
        self.assertTrue(result["scope_changed"])
        self.assertIn("not comparable", result["note"])
        changed_version = dict(changed_route, static_feed_version="v2", feed_timestamp=1040)
        result = record_commute_observation(self.db, "college", changed_version, 1050)
        self.assertTrue(result["scope_changed"])
        next_count = dict(changed_version, matched_buses=3, feed_timestamp=1060)
        result = record_commute_observation(self.db, "college", next_count, 1070)
        self.assertTrue(result["changed"])
        self.assertFalse(result["scope_changed"])
        # Neither invalid new scope nor valid repeated/older scope replaces it.
        old = get_commute_observation(self.db, "college")
        invalid = dict(next_count, static_route_id="invalid scope", feed_timestamp=1080)
        self.assertFalse(record_commute_observation(self.db, "college", invalid, 1090)["changed"])
        self.assertFalse(record_commute_observation(self.db, "college", initial, 1080)["changed"])
        self.assertEqual(get_commute_observation(self.db, "college"), old)

    def test_change_or_forget_invalidates_observation(self):
        self.save()
        self.record()
        self.save()
        self.assertIsNotNone(get_commute_observation(self.db, "college"))
        self.save(destination_id="003")
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.record()
        self.assertTrue(forget_commute(self.db, "college"))
        self.assertIsNone(get_commute(self.db, "college"))
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.save()
        self.assertIsNone(get_commute_observation(self.db, "college"))

    def test_only_saved_bus_commute_accepts_aggregate(self):
        self.save(mode="metro")
        self.assertFalse(self.record()["changed"])
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.assertTrue(forget_commute(self.db, "college"))
        self.assertFalse(self.record()["changed"])
        self.assertIsNone(get_commute_observation(self.db, "college"))
        self.save()
        self.record(static_feed_version="contains spaces and raw text")
        self.assertNotIn("static_feed_version",
                         get_commute_observation(self.db, "college")["summary"])


if __name__ == "__main__":
    unittest.main()
