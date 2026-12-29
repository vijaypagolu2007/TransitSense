"""Offline, fictional schedules: bounded discovery, identity and recommendation."""
from contextlib import closing
from pathlib import Path
import unittest
from unittest.mock import patch

import test_v11_walk_multimodal as f
from test_v70_point_api import fixture, request
from scripts.ui_fixture import fixture_service
from transitsense import gtfs, memory, multimodal


def add_feed(svc, mode, stops, trips):
    archive = f.transit_fixture_archive(
        svc.index_dir, mode, [(sid, f.point(x, 0)) for sid, x in stops],
        [(name, end, 0) for name, _, end, _, _ in trips],
        [row for name, start, end, dep, arr in trips
         for row in ((name, start, 1, dep), (name, end, 2, arr))])
    gtfs.build_index(mode, svc.index_dir / (mode + ".sqlite3"), archive)


class RecommendationTests(unittest.TestCase):
    def test_fourth_boarding_point_recovers_bounded_failure(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", 2), ("C", 3), ("D", 4), ("Z", 41), ("X", 20)],
                     [(sid, sid, "X", "08:12:00", "08:25:00") for sid in "ABC"] +
                     [("express", "D", "Z", "08:15:00", "08:29:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(x, x, 0) for x in (0, 1, 2, 3, 4, 41, 42)],
                                [f.way([0, 1, 2, 3, 4]), f.way([41, 42])])
            payload = request(allow_transfer=False, arrive_by="08:35")
            old = svc.dispatch("auto-point-bus", payload)
            self.assertEqual(old["status"], "partial_no_option", old)
            self.assertIn("access_proof_candidate_cap", old["coverage"]["truncation_reasons"])
            result = svc.dispatch("recommend", payload)
            self.assertEqual(result["recommended_index"], 0, result)
            self.assertEqual(result["journeys"][0]["legs"][0]["from_stop_id"], "D")

    def test_exact_coordinates_need_no_graph_but_id_must_match(self):
        with fixture(walking=False) as (svc, _):
            payload = request(origin={**f.point(1, 0), "stop_id": "B0"},
                              destination={**f.point(41, 0), "stop_id": "B1"})
            result = svc.dispatch("recommend", payload)
            self.assertEqual(result["journeys"][0]["total_elapsed_seconds"], 1500)
            self.assertTrue(all(w["path"] == [] for w in result["journeys"][0]["walks"]))
            self.assertIn("Metro disabled", str(result["notes"]))
            self.assertEqual(svc.dispatch("recommend", dict(payload, transport="metro"))["status"], "unavailable")
            payload["origin"]["stop_id"] = "B1"
            self.assertEqual(svc.dispatch("recommend", payload)["status"], "invalid_request")
            self.assertIn("walking index", svc.dispatch("recommend", request())["reason"])

    def test_no_silent_colocated_id_substitution(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", 1), ("Z", 41)],
                     [("slow", "A", "Z", "08:10:00", "08:29:00"),
                      ("fast", "B", "Z", "08:10:00", "08:20:00")])
            payload = request(origin={**f.point(1, 0), "stop_id": "A"}, destination=f.point(41, 0))
            r = svc.dispatch("recommend", payload)
            self.assertEqual([j["legs"][0]["trip_id"] for j in r["journeys"]], ["slow"])

    def test_rank_includes_wait_station_allowance_and_walk(self):
        with fixture() as (svc, _):
            add_feed(svc, "metro", [("M", 1), ("N", 41)],
                     [("shortRide", "M", "N", "08:17:00", "08:19:00")])
            result = svc.dispatch("recommend", request(arrive_by="08:28"))
            self.assertEqual([j["mode"] for j in result["journeys"]], ["bus", "metro"])
            self.assertEqual(result["recommended_index"], 0)
            for mode in ("bus", "metro"):
                filtered = svc.dispatch("recommend", request(transport=mode))
                self.assertEqual([j["mode"] for j in filtered["journeys"]], [mode])
            self.assertGreater(result["journeys"][0]["total_elapsed_seconds"], 25*60)
            self.assertEqual(result["journeys"][1]["scheduled_deadline_status"], "schedule_suggests_after_deadline")
            self.assertIsNone(svc.dispatch("recommend", request(arrive_by="08:24"))["recommended_index"])
            self.assertEqual(svc.dispatch("recommend", request(arrive_by="07:55"))["status"], "invalid_request")

    def test_metro_works_independently(self):
        with fixture(bus=False) as (svc, _):
            add_feed(svc, "metro", [("M", 1), ("N", 41)], [("T", "M", "N", "08:12:00", "08:17:00")])
            result = svc.dispatch("recommend", request())
            self.assertEqual([j["mode"] for j in result["journeys"]], ["metro"])

    def test_mixed_requires_valid_config_path_and_permission(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("B0", 1), ("B1", 20)], [("T", "B0", "B1", "08:05:00", "08:15:00")])
            add_feed(svc, "metro", [("M0", 21), ("M1", 41)], [("U", "M0", "M1", "08:35:00", "08:45:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(x, x, 0) for x in (0, 1, 20, 21, 41, 42)],
                                [f.way([0, 1]), f.way([20, 21]), f.way([41, 42])])
            config = svc.index_dir.resolve() / "synthetic.json"
            with patch.object(multimodal, "INTERCHANGE_FILE", config):
                for raw in (None, "{", "[]", '[{"bus_stop_id":"B1"}]'):
                    if raw:
                        config.write_text(raw)
                    self.assertFalse(svc.dispatch("recommend", request())["journeys"])
                config.write_text((Path(__file__).resolve().parents[1] / "interchanges.example.json").read_text())
                self.assertFalse(svc.dispatch("recommend", request(allow_transfer=False))["journeys"])
                result = svc.dispatch("recommend", request(arrive_by="09:00"))
                self.assertEqual([j["mode"] for j in result["journeys"]], ["mixed"], result)
                self.assertEqual(result["recommended_index"], 0)

    def test_unavailable_time_access_and_caps_have_distinct_explanations(self):
        with fixture(bus=False) as (svc, _):
            self.assertEqual(svc.dispatch("recommend", request())["status"], "unavailable")
        with fixture() as (svc, _):
            late = svc.dispatch("recommend", request(depart_at="2026-12-25T09:00", arrive_by=None))
            self.assertIn("departure", late["reason"])
            isolated = svc.dispatch("recommend", request(origin=f.point(0, 2)))
            self.assertIn("walking path", isolated["reason"])
            with patch.object(multimodal, "MAX_DIRECT_CHECKS", 0):
                limited = svc.dispatch("recommend", request(allow_transfer=False))
                self.assertEqual(limited["status"], "partial_no_option")
                self.assertIn("incomplete", limited["decision"]["title"])

    def test_bus_change_requires_an_eligible_connection(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", 20), ("C", 21), ("Z", 41)],
                     [("first", "A", "B", "08:05:00", "08:15:00"),
                      ("impossible", "C", "Z", "08:16:00", "08:25:00"),
                      ("allowed", "C", "Z", "08:24:00", "08:39:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(x, x, 0) for x in (0, 1, 20, 21, 41, 42)],
                                [f.way([0, 1]), f.way([20, 21]), f.way([41, 42])])
            self.assertFalse(svc.dispatch("recommend", request(allow_transfer=False))["journeys"])
            r = svc.dispatch("recommend", request(arrive_by="08:45"))
            self.assertEqual([leg["trip_id"] for leg in r["journeys"][0]["legs"]], ["first", "allowed"])
            self.assertEqual(r["journeys"][0]["transfer"]["kind"], "walking_stop_change")

    def test_no_live_or_memory_scope(self):
        with fixture() as (svc, _):
            for key in ("live", "remember", "watch", "model"):
                self.assertEqual(svc.dispatch("recommend", request(**{key: True}))["status"], "invalid_request")
            self.assertFalse(svc.dispatch("recommend", request())["live_requested"])

    def test_opt_in_literal_metro_catalog_only(self):
        with fixture(bus=False) as (svc, _):
            query = {"query": "StationAlpha"}
            enabled = {**query, "include_metro": True}
            self.assertFalse(svc.dispatch("point-catalog", enabled)["availability"]["metro_stops"])
            add_feed(svc, "metro", [("StationAlpha", 1), ("StationZulu", 41)],
                     [("rail", "StationAlpha", "StationZulu", "08:15:00", "08:25:00")])
            default = svc.dispatch("point-catalog", query)
            self.assertNotIn("metro_stops", default["availability"])
            self.assertFalse(default["candidates"])
            self.assertFalse(svc.dispatch("point-catalog", {**enabled, "suggestions": True})["candidates"])
            r = svc.dispatch("point-catalog", enabled)
            self.assertTrue(r["availability"]["metro_stops"])
            self.assertEqual(len(r["candidates"]), 1)
            station = r["candidates"][0]
            self.assertEqual(station["entry_type"], "indexed_metro_stop")
            self.assertEqual(station["stop_id"], "StationAlpha")
            self.assertEqual(station["coordinate_basis"], "indexed_stop_coordinate")
            self.assertEqual(svc.dispatch("point-catalog", {**query, "include_metro": 1})["status"], "invalid_request")

    def test_metro_identity_and_station_allowances_survive_both_searches(self):
        with fixture() as (svc, _):
            add_feed(svc, "metro", [("M0", 1), ("M1", 41), ("M2", 1)],
                     [("intended", "M0", "M1", "08:12:00", "08:25:00"),
                      ("wrong", "M2", "M1", "08:12:00", "08:20:00"),
                      ("tooEarly", "M0", "M1", "08:03:00", "08:14:00")])
            payload = request(origin={**f.point(1, 0), "metro_stop_id": "M0"},
                              destination={**f.point(41, 0), "metro_stop_id": "M1"})
            result = svc.dispatch("recommend", payload)
            self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]], ["intended"], result)
            self.assertEqual(result["journeys"][0]["total_station_access_allowance_seconds"], 960)
            self.assertEqual(result["journeys"][0]["total_elapsed_seconds"], 33*60)
            self.assertIsNone(result["recommended_index"])
            for extra in ({"stop_id": "B0"}, {"metro_stop_id": "M1"}, {"metro_stop_id": "unknown"}):
                modified = {**payload, "origin": {**payload["origin"], **extra}}
                self.assertEqual(svc.dispatch("recommend", modified)["status"], "invalid_request")

    def test_recommend_leaves_legacy_memory_and_exact_stop_draft_untouched(self):
        with fixture_service() as (svc, calls):
            with closing(memory.connect(svc.memory_db)) as conn:
                memory.save(conn, "prior", "fixture-route")
            before = svc.memory_db.read_bytes()
            draft = dict(mode="bus", origin_id="beta", destination_id="gamma",
                         depart_at="2026-12-25T08:00+05:30", arrive_by="08:20", max_transfers=0)
            old = svc.dispatch("plan", draft)
            self.assertEqual(old["status"], "ok")
            def exact(query):
                entries = svc.dispatch("point-catalog", {"query": query, "include_metro": True})["candidates"]
                stop = next(row for row in entries if row["entry_type"] == "indexed_bus_stop")
                return {key: stop[key] for key in ("lat", "lon", "name", "stop_id")}

            now = svc.dispatch("recommend", dict(origin=exact("Beta"), destination=exact("Gamma"),
                                                  depart_at=draft["depart_at"], arrive_by=draft["arrive_by"]))
            self.assertEqual(now["recommended_index"], 0)
            after = svc.dispatch("plan", draft)
            self.assertEqual(old["journeys"], after["journeys"])
            self.assertEqual(svc.memory_db.read_bytes(), before)
            self.assertFalse(any(calls[key] for key in ("model_calls", "live_calls", "source_calls")))
