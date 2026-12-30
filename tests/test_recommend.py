"""Offline, fictional schedules: bounded discovery, identity and recommendation."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

import test_v11_walk_multimodal as f
from test_v70_point_api import fixture, request
from scripts.ui_fixture import fixture_service
from transitsense import gtfs, memory, multimodal, walking


def add_feed(svc, mode, stops, trips):
    archive = f.transit_fixture_archive(
        svc.index_dir, mode, [(sid, f.point(x, 0)) for sid, x in stops],
        [(name, end, 0) for name, _, end, _, _ in trips],
        [row for name, start, end, dep, arr in trips
         for row in ((name, start, 1, dep), (name, end, 2, arr))])
    gtfs.build_index(mode, svc.index_dir / (mode + ".sqlite3"), archive)


class RecommendationTests(unittest.TestCase):
    def test_walk_graph_reads_share_a_scoped_read_only_snapshot(self):
        with fixture() as (svc, _):
            graph = walking.WalkingGraph(svc.walk_dir)
            with graph._open() as db:
                db.execute("SELECT id FROM nodes LIMIT 1").fetchone()
                self.assertTrue(db.in_transaction)
                self.assertEqual(db.execute("PRAGMA query_only").fetchone()[0], 1)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("UPDATE nodes SET snap=0 WHERE 0")
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")

    def test_pin_tolerance_never_applies_to_indexed_stops(self):
        with fixture(walking=False) as (svc, _):
            f.create_walk_graph(svc.walk_dir, [f.node(1, 0, 0), f.node(2, 1, .35),
                                f.node(3, 41, .35), f.node(4, 42, 0)], [f.way([1, 2]), f.way([3, 4])])
            result = svc.dispatch("recommend", request())
            self.assertFalse(result["journeys"])
            self.assertEqual(result["coverage"]["candidate_access_counts"]["bus"], 0)
            self.assertEqual(result["coverage"]["candidate_egress_counts"]["bus"], 0)
            stop = {**f.point(1, 0), "stop_id": "B0"}
            self.assertFalse(svc.dispatch("recommend", request(destination=stop))["journeys"])
            board = svc.dispatch("nearby", dict(mode="bus", **f.point(0, 0), include_walk=True))
            self.assertEqual(board["candidates"][0]["stop_id"], "B0")
            self.assertNotIn("walk", board["candidates"][0])

    def test_both_pin_gaps_count_in_elapsed_time_but_are_never_drawn(self):
        with fixture() as (svc, _):
            payload = request(origin=f.point(0, .35), destination=f.point(42, .4))
            result = svc.dispatch("recommend", payload)
            self.assertEqual(result["recommended_index"], 0, result)
            trip = result["journeys"][0]
            access, egress = trip["walks"]
            self.assertEqual([w["kind"] for w in trip["walks"]], ["access", "egress"])
            self.assertEqual(access["path"], [f.point(0, 0), f.point(1, 0)])
            self.assertEqual(egress["path"], [f.point(41, 0), f.point(42, 0)])
            self.assertGreater(access["origin_snap_m"], 30)
            self.assertGreater(egress["destination_snap_m"], 30)
            for w in (access, egress):
                self.assertEqual(w["elapsed_seconds"], w["mapped_walk_seconds"] + w["assumed_gap_seconds"])
                self.assertGreater(w["assumed_gap_seconds"], 0)
            leg = trip["legs"][0]
            self.assertEqual(leg["geometry"]["type"], "gtfs_shape")
            self.assertGreater(leg["geometry"]["distance_m"], 4000)
            self.assertLessEqual(access["arrival"], leg["departure"])
            self.assertEqual(egress["departure"], leg["arrival"])
            self.assertEqual(egress["arrival"], trip["arrival"])
            self.assertEqual(trip["total_elapsed_seconds"], 25*60 + egress["elapsed_seconds"])
            # The access allowance must not let an already departed bus qualify.
            late = svc.dispatch("recommend", dict(payload, depart_at="2026-12-25T08:04"))
            self.assertFalse(late["journeys"])
            self.assertIn("departure", late["reason"])

    def test_one_exact_endpoint_and_direct_walk_in_both_directions(self):
        with fixture() as (svc, _):
            a, b = {**f.point(1, 0), "stop_id": "B0"}, {**f.point(41, 0), "stop_id": "B1"}
            for fields, kinds in ((dict(origin=a), ["exact_indexed_stop", "osm_pedestrian_path"]),
                                  (dict(destination=b), ["osm_pedestrian_path", "exact_indexed_stop"])):
                result = svc.dispatch("recommend", request(**fields))
                trip = result["journeys"][0]
                self.assertEqual([w["type"] for w in trip["walks"]], kinds)
                self.assertEqual(trip["legs"][0]["trip_id"], "T")
            for start, end in ((f.point(0, 0), a), (a, f.point(0, 0))):
                r = svc.dispatch("recommend", request(origin=start, destination=end))
                self.assertEqual(r["recommended_index"], 0, r)
                trip = r["journeys"][0]
                self.assertEqual((trip["mode"], trip["legs"], trip["transfers"]), ("walk", [], 0))
                self.assertEqual(trip["walks"][0]["kind"], "direct")
                self.assertEqual(trip["walks"][0]["path"], [{k: p[k] for k in ("lat", "lon")} for p in (start, end)])
                self.assertEqual(trip["total_elapsed_seconds"], (datetime.fromisoformat(trip["arrival"])-f.NOW).total_seconds())
                self.assertFalse(svc.dispatch("recommend", request(origin=start, destination=end, transport="bus"))["journeys"])

    def test_direct_walk_competes_with_wait_and_never_overrides_deadline(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", 4)], [("later", "A", "B", "08:11:00", "08:16:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(n, n, 0) for n in range(6)], [f.way(list(range(6)))])
            payload = request(destination=f.point(5, 0), allow_transfer=False)
            result = svc.dispatch("recommend", payload)
            self.assertEqual([j["mode"] for j in result["journeys"]], ["walk", "bus"])
            self.assertEqual(result["recommended_index"], 0)
            self.assertIsNone(svc.dispatch("recommend", dict(payload, arrive_by="08:01"))["recommended_index"])
            bus = svc.dispatch("recommend", dict(payload, transport="bus"))["journeys"][0]
            self.assertEqual(bus["mode"], "bus")
            self.assertEqual(bus["legs"][0]["geometry"]["type"], "stop_sequence_schematic")
            self.assertNotIn("distance_m", bus["legs"][0]["geometry"])

    def test_direct_walk_requires_distinct_connected_nodes_in_travel_order(self):
        with fixture(walking=False) as (svc, _):
            f.create_walk_graph(svc.walk_dir, [f.node(n, n, 0) for n in (0, 1, 2, 3)],
                                [f.way([0, 1], {"highway": "footway", "oneway:foot": "yes"}), f.way([2, 3])])
            stop = {**f.point(1, 0), "stop_id": "B0"}
            forward = svc.dispatch("recommend", request(destination=stop))
            self.assertEqual(forward["journeys"][0]["mode"], "walk")
            for dest in (f.point(0, 0), f.point(2, 0), f.point(1, .1)):
                r = svc.dispatch("recommend", request(origin=stop, destination=dest))
                self.assertFalse(r["journeys"], r)
                self.assertTrue(r["decision"]["next_step"])

    def test_impossible_stop_snaps_do_not_exhaust_access_attempts(self):
        with fixture(bus=False, walking=False) as (svc, _):
            stops = [("X"+str(i), 1+i/10) for i in range(10)]
            add_feed(svc, "bus", stops+[("A", 3), ("B", 41)],
                     [(s, s, "B", "08:06:00", "08:24:00") for s, _ in stops+[("A", 3)]])
            f.create_walk_graph(svc.walk_dir, [f.node(n, n, 0) for n in (0, 3, 41, 42)],
                                [f.way([0, 3]), f.way([41, 42])])
            r = svc.dispatch("recommend", request(allow_transfer=False))
            self.assertEqual(r["journeys"][0]["legs"][0]["from_stop_id"], "A")
            self.assertEqual(r["coverage"]["mapped_walk_checks"], 3)

    def test_selected_id_survives_a_crowded_colocated_shortlist(self):
        with fixture(bus=False, walking=False) as (svc, _):
            cluster = [("A%02d" % i, 1) for i in range(31)] + [("selected", 1)]
            add_feed(svc, "bus", cluster + [("Z", 41)],
                     [(sid, sid, "Z", "08:06:00", "08:24:00") for sid, _ in cluster])
            r = svc.dispatch("recommend", request(
                origin={**f.point(1, 0), "stop_id": "selected"},
                destination={**f.point(41, 0), "stop_id": "Z"}))
            self.assertEqual([j["legs"][0]["from_stop_id"] for j in r["journeys"]], ["selected"])
            self.assertIn("access_shortlist_cap", r["coverage"]["truncation_reasons"])

    def test_direct_walk_has_a_reserved_check_before_transit_fanout(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", 4)], [("T", "A", "B", "08:06:00", "08:24:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(n, n, 0) for n in range(6)], [f.way(list(range(6)))])
            with patch.object(multimodal, "MAX_WALK_CHECKS", 1):
                r = svc.dispatch("recommend", request(destination=f.point(5, 0), allow_transfer=False))
            self.assertEqual(r["journeys"][0]["mode"], "walk")
            self.assertTrue(r["coverage"]["search_truncated"])
            self.assertEqual(r["coverage"]["mapped_walk_checks"], 1)

    def test_unrounded_walk_time_catches_bus_and_keeps_later_direct_option(self):
        with fixture(bus=False, walking=False) as (svc, _):
            # 100.7 m takes 84 seconds. Re-timing the rounded 101 m takes 85.
            add_feed(svc, "bus", [("A", .949), ("Z", 41)],
                     [("tight", "A", "Z", "08:01:24", "08:19:00"),
                      ("later", "A", "Z", "08:10:00", "08:25:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(1, 0, 0), f.node(2, .949, 0)], [f.way([1, 2])])
            payload = request(destination={**f.point(41, 0), "stop_id": "Z"}, allow_transfer=False)
            r = svc.dispatch("recommend", payload)
            self.assertEqual([j["legs"][0]["trip_id"] for j in r["journeys"]], ["tight", "later"])
            self.assertEqual(r["journeys"][0]["walks"][0]["elapsed_seconds"], 84)
            self.assertEqual(r["coverage"]["direct_schedule_checks"], 1)
            late = svc.dispatch("recommend", dict(payload, depart_at="2026-12-25T08:00:01"))
            self.assertEqual([j["legs"][0]["trip_id"] for j in late["journeys"]], ["later"])

    def test_failures_explain_snap_direction_index_and_inactive_service(self):
        with fixture() as (svc, _):
            for side in ("origin", "destination"):
                r = svc.dispatch("recommend", request(**{side: f.point(0 if side=="origin" else 42, .6)}))
                self.assertFalse(r["journeys"])
                self.assertIn("60 m", r["reason"])
                self.assertIn("From" if side=="origin" else "To", r["reason"])
                self.assertIn("pin", r["decision"]["next_step"])
            outside = svc.dispatch("recommend", request(depart_at="2036-12-25T08:00"))
            self.assertFalse(outside["journeys"])
            self.assertIn("calendar", outside["reason"])
        with fixture(walking=False) as (svc, _):
            r = svc.dispatch("recommend", request())
            self.assertIn("walking index", r["reason"])
            self.assertFalse(r["journeys"])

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
            # Only the free pins can use the wider search. The transfer and
            # the four stop endpoints remain under the indexed stop cap.
            for screen in (True, False):
                payload = request(origin=f.point(0, .35), destination=f.point(42, .4),
                                  arrive_by="08:45", snap_screening=screen, allow_transfer=True)
                r = svc.dispatch("recommend", payload)
                access, change, egress = r["journeys"][0]["walks"]
                self.assertGreater(access["origin_snap_m"], 30)
                self.assertGreater(egress["destination_snap_m"], 30)
                self.assertLessEqual(max(change["origin_snap_m"], change["destination_snap_m"]), 30)
                self.assertFalse(svc.dispatch("auto-point-bus", payload)["journeys"])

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
