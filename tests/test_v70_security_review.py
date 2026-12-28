"""Independent V7 trust-boundary regression review (synthetic local fixtures)."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import sqlite3
import unittest
from unittest.mock import patch

import test_v70_point_api as fixture_module
import test_v11_walk_multimodal as f
from transitsense import point_bus_auto, routing


class PointSecurityReview(unittest.TestCase):
    def test_core_geometry_cannot_override_indexed_leg_shape(self):
        with fixture_module.fixture() as (svc, calls):
            original = point_bus_auto.plan
            def altered(*args, **kwargs):
                result = original(*args, **kwargs)
                result["journeys"][0]["legs"][0]["geometry"] = {
                    "type": "gtfs_shape", "path": [{"lat": 17.22222, "lon": 78.22222},
                                                   {"lat": 17.33333, "lon": 78.33333}],
                    "private": "PRIVATE-FORGED-GEOMETRY"}
                return result
            with patch.object(point_bus_auto, "plan", side_effect=altered):
                result = svc.dispatch("auto-point-bus", fixture_module.request())
            self.assertEqual(result["status"], "ok", result)
            geometry = result["journeys"][0]["legs"][0]["geometry"]
            self.assertEqual(geometry["type"], "gtfs_shape")
            self.assertIn(f.point(10,1), geometry["path"])
            self.assertNotIn("PRIVATE-FORGED-GEOMETRY", json.dumps(result))
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())

    def test_forged_core_walk_timing_or_final_deadline_never_exposed(self):
        # This checks a regression/fault inside the planner boundary, not the
        # normal trusted core. HTTP wrappers must not turn malformed plans into
        # a usable deadline recommendation or expose invented geometry.
        with fixture_module.fixture() as (svc, calls):
            original = point_bus_auto.plan
            early = f.NOW.isoformat()
            def false_arrival(result):
                j = result["journeys"][0]
                j.update(arrival=early, arrival_window=[early, early])
            def wrong_path(result):
                result["journeys"][0]["walks"][0]["path"] = [
                    {"lat": 17.22222, "lon": 78.22222},
                    {"lat": 17.33333, "lon": 78.33333}]
            def wrong_egress_target(result):
                result["journeys"][0]["walks"][-1]["to"] = {
                    "name": "Wrong endpoint", "lat": 17.4, "lon": 78.5}
            def wrong_deadline(result):
                j = result["journeys"][0]
                j["scheduled_deadline_status"] = "schedule_suggests_after_deadline"
                # Arrives before 08:30 but claims deadline miss; recommended
                # index is internally inconsistent with the rewritten state.
                j["deadline"]["status"] = "schedule_suggests_after_deadline"
            for inject in (false_arrival, wrong_path, wrong_egress_target, wrong_deadline):
                with self.subTest(inject=inject.__name__):
                    def altered(*args, **kwargs):
                        r = original(*args, **kwargs)
                        inject(r)
                        return r
                    with patch.object(point_bus_auto, "plan", side_effect=altered):
                        r = svc.dispatch("auto-point-bus", fixture_module.request())
                    self.assertNotEqual(r.get("status"), "ok", r)
                    self.assertFalse(r.get("journeys"))
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())

    def test_graph_commit_in_wal_cannot_return_stale_walking_proof(self):
        with fixture_module.fixture() as (svc, calls):
            db = svc.walk_dir / "walk.sqlite3"
            writer = sqlite3.connect(db)
            try:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
                writer.execute("PRAGMA wal_autocheckpoint=0")
                original = point_bus_auto.plan
                def changed(*args, **kwargs):
                    r = original(*args, **kwargs)
                    if r.get("status") == "ok":
                        # File metadata can remain unchanged while the WAL
                        # carries a new committed graph lacking these edges.
                        writer.execute("DELETE FROM edges")
                        writer.commit()
                    return r
                with patch.object(point_bus_auto, "plan", side_effect=changed):
                    r = svc.dispatch("auto-point-bus", fixture_module.request())
                self.assertNotEqual(r.get("status"), "ok", r)
                self.assertFalse(r.get("journeys"))
            finally:
                writer.close()
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())

    def test_valid_refreshed_graph_metadata_still_supports_mapped_walk(self):
        with fixture_module.fixture() as (svc, calls):
            db = svc.walk_dir / "walk.sqlite3"
            writer = sqlite3.connect(db)
            try:
                writer.executemany("INSERT OR REPLACE INTO metadata VALUES (?,?)", [
                    ("sha256", "b" * 64), ("snapshot", "2026-12-25T01:00:00Z"),
                    ("snapshot_basis", "server_last_modified"),
                    ("retrieved_at", "2026-12-25T01:01:00Z"),
                ])
                writer.commit()
            finally:
                writer.close()
            r = svc.dispatch("auto-point-bus", fixture_module.request())
            self.assertEqual(r.get("status"), "ok", r)
            self.assertEqual(r["walk_graph_sha256"], "b" * 64)
            for walk in r["journeys"][0]["walks"]:
                self.assertEqual(walk["evidence"]["sha256"], "b" * 64)
                self.assertEqual(walk["evidence"]["snapshot"], "2026-12-25T01:00:00Z")
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())

    def test_exact_indexed_stop_endpoints_have_no_fabricated_walk(self):
        with fixture_module.fixture() as (svc, calls):
            request = fixture_module.request(
                origin={**f.point(1,0), "name": "Indexed boarding point"},
                destination={**f.point(41,0), "name": "Indexed alighting point"})
            result = svc.dispatch("auto-point-bus", request)
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(result["origin"], request["origin"])
            self.assertEqual(result["destination"], request["destination"])
            j = result["journeys"][0]
            self.assertEqual([w["kind"] for w in j["walks"]], ["access","egress"])
            self.assertEqual([w["type"] for w in j["walks"]], ["exact_indexed_stop"] * 2)
            for w in j["walks"]:
                self.assertFalse(w["path"])
                self.assertEqual(w["elapsed_seconds"], 0)
                self.assertEqual(w["mapped_distance_m"], 0)
                self.assertEqual(w["mapped_walk_seconds"], 0)
                self.assertEqual(w["departure"], w["arrival"])
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())


if __name__ == "__main__":
    unittest.main()
