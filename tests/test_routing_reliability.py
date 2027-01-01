"""Independent, offline counterexamples for automatic routing on tiny feeds."""
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import math
import random
import sqlite3
import time
import unittest

import test_v11_walk_multimodal as f
from test_gtfs import BASE
from test_recommend import add_feed
from test_v70_point_api import fixture, request
from transitsense import gtfs, multimodal, routing, search_limits, stop_board, walking
from transitsense.walk_to_stops import verified_walk


def exact(sid, x):
    return dict(f.point(x, 0), stop_id=sid)


def build(root, files, mode="bus"):
    archive = root / "fixture.zip"
    with ZipFile(archive, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    db = root / (mode + ".sqlite3")
    gtfs.build_index(mode, db, archive)
    return db


class ScheduleEvidenceTests(unittest.TestCase):
    def test_clipping_a_parent_keeps_transfer_bans_and_minimum_times(self):
        # At A the change from one trip to the next takes exactly 6 minutes.
        # Moving only the parent across the clip cannot create a connection.
        times = ("trip_id,stop_id,stop_sequence,arrival_time,departure_time\n"
                 "T,B,1,08:02:00,08:02:00\nT,A,2,08:10:00,08:10:00\n"
                 "U,A,1,08:16:00,08:16:00\nU,C,2,08:25:00,08:25:00\n")
        with fixture(bus=False, walking=False) as (svc, _):
            for location in ("17.19999,78.5", "17.70001,78.5", "17.4,78.19999", "17.4,78.70001"):
                for rule, allowed in (("3,", False), ("2,361", False), ("2,360", True)):
                    with self.subTest(location=location, rule=rule):
                        files = dict(BASE)
                        files["stops.txt"] = files["stops.txt"].replace("17.4,78.5,,1", location + ",,1")
                        files["stop_times.txt"] = times
                        files["transfers.txt"] = ("from_stop_id,to_stop_id,transfer_type,min_transfer_time\n"
                                                  "P,P," + rule + "\n")
                        with closing(gtfs.open_index(build(svc.index_dir, files))) as db:
                            self.assertIsNone(db.execute("SELECT 1 FROM stops WHERE stop_id='P'").fetchone())
                            self.assertEqual(db.execute("SELECT count(*) FROM transfers").fetchone()[0], 4)
                            self.assertEqual(bool(routing.plan_journeys(db, "B", "C", f.NOW)["journeys"]), allowed)
                        payload = request(origin={"stop_id": "B", "lat": 17.41, "lon": 78.51},
                                          destination={"stop_id": "C", "lat": 17.42, "lon": 78.52})
                        self.assertEqual(bool(svc.dispatch("recommend", payload)["journeys"]), allowed)

    def test_clipped_parent_expansion_limit_is_cumulative_and_atomic(self):
        files = dict(BASE)
        files["stops.txt"] = files["stops.txt"].replace("17.4,78.5,,1", "17.19999,78.5,,1")
        files["transfers.txt"] = "from_stop_id,to_stop_id,transfer_type\nP,A,3\nP,B,3\n"
        with TemporaryDirectory() as folder, patch.object(gtfs, "MAX_PROJECTED_TRANSFERS", 3):
            root = Path(folder)
            path = build(root, BASE)
            before = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "expansion"):
                build(root, files)
            self.assertEqual(path.read_bytes(), before)

    def test_explicit_wrong_mode_and_unverified_attribution(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for mode, code in (("bus", 1), ("metro", 3)):
                files = dict(BASE)
                files["routes.txt"] = f"route_id,route_short_name,route_type\nR,10,{code}\n"
                with self.assertRaisesRegex(ValueError, "mode"):
                    build(root, files, mode)
            with closing(gtfs.open_index(build(root, BASE))) as db:
                result = stop_board.departures(db, "A", f.NOW)
                self.assertIn("Local indexed", result["source_attribution"])
                self.assertNotIn("TGSRTC", str(result))

    def test_explicit_route_type_must_be_a_supported_numeric_mode(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for mode, correct, wrong in (("bus", "03", "01"), ("metro", "01", "03")):
                for code in (correct, wrong, "0", "2", "4", "X", "-1"):
                    with self.subTest(mode=mode, code=code):
                        files = dict(BASE)
                        files["routes.txt"] = f"route_id,route_short_name,route_type\nR,10,{code}\n"
                        if code == correct:
                            self.assertTrue(build(root, files, mode).is_file())
                        else:
                            with self.assertRaises(ValueError):
                                build(root, files, mode)

    def test_moving_station_outside_clip_preserves_platform_override(self):
        with TemporaryDirectory() as folder:
            for clipped in (False, True):
                for rules in ("P,P,2,900\nA,A,2,300\n", "A,A,2,300\nP,P,2,900\n"):
                    with self.subTest(clipped=clipped, rules=rules):
                        files = dict(BASE)
                        if clipped:
                            files["stops.txt"] = files["stops.txt"].replace("17.4,78.5,,1", "17.19999,78.5,,1")
                        files["stop_times.txt"] = ("trip_id,stop_id,stop_sequence,arrival_time,departure_time\n"
                                                  "T,B,1,08:01:00,08:01:00\nT,A,2,08:10:00,08:10:00\n"
                                                  "U,A,1,08:16:00,08:16:00\nU,C,2,08:25:00,08:25:00\n")
                        files["transfers.txt"] = "from_stop_id,to_stop_id,transfer_type,min_transfer_time\n" + rules
                        with closing(gtfs.open_index(build(Path(folder), files))) as db:
                            options = routing.plan_journeys(db, "B", "C", f.NOW, same_stop_only=True)
                            self.assertEqual(options["journeys"][0]["transfer"]["min_transfer_seconds"], 300)

    def test_unboardable_intermediates_cannot_fill_the_transfer_sample(self):
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [("in", "A", "X", "08:02:00", "08:10:00"),
                     ("valid1", "A", "Y", "08:03:00", "08:11:00"),
                     ("valid2", "Y", "Z", "08:17:00", "08:38:00")]
            trips += [(f"early{i}", "X", "Z", "08:16:00", f"08:2{i}:00") for i in range(3)]
            add_feed(svc, "bus", [("A", 0), ("X", 21), ("Y", 23), ("Z", 42)], trips)
            path = svc.index_dir / "bus.sqlite3"
            for kind in (1, 2, 3, 4):
                with self.subTest(kind=kind):
                    with closing(sqlite3.connect(path)) as db, db:
                        db.execute("UPDATE stops SET location_type=? WHERE stop_id='X'", (kind,))
                    with closing(gtfs.open_index(path)) as db:
                        answer = routing.plan_journeys(db, "A", "Z", f.NOW, same_stop_only=True, limit=3)
                        self.assertEqual([j["transfer"]["from_stop_id"] for j in answer["journeys"]], ["Y"])
                    r = svc.dispatch("recommend", request(origin=exact("A", 0), destination=exact("Z", 42)))
                    self.assertEqual([j["legs"][1]["trip_id"] for j in r["journeys"]], ["valid2"])

    def test_unused_service_cannot_hide_expired_calendar(self):
        with fixture() as (svc, _):
            with closing(sqlite3.connect(svc.index_dir / "bus.sqlite3")) as db, db:
                db.execute("INSERT INTO calendar VALUES('unused',1,1,1,1,1,1,1,'20360101','20371231')")
            result = svc.dispatch("recommend", request(depart_at="2036-12-25T08:00"))
            self.assertTrue(result["coverage"]["inactive_calendar"])
            self.assertIn("calendar", result["reason"])

    def test_entrance_is_not_a_platform_even_with_bad_stop_times(self):
        with fixture() as (svc, _):
            path = svc.index_dir / "bus.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE stops SET location_type=2 WHERE stop_id='B0'")
            with closing(gtfs.open_index(path)) as db:
                self.assertIsNone(multimodal._stop(db, "B0"))
                self.assertFalse(routing.plan_journeys(db, "B0", "B1", f.NOW)["journeys"])
            self.assertFalse(svc.dispatch("recommend", request())["journeys"])


class WalkingEvidenceTests(unittest.TestCase):
    def test_importer_directional_allowlist_matches_hand_authored_edges(self):
        cases = [({"access:forward": "no"}, {(2, 1)}),
                 ({"access:backward": "private"}, {(1, 2)}),
                 ({"access:forward": "no", "foot:forward": "yes"}, {(1, 2), (2, 1)}),
                 ({"access:forward:conditional": "no @ (Mo-Fr)"}, set()),
                 ({"access:backward:conditional": "no @ (Mo-Fr)"}, set()),
                 ({"highway": "steps", "conveying": "forward"}, {(1, 2)}),
                 ({"highway": "steps", "conveying": "backward"}, {(2, 1)}),
                 ({"highway": "steps", "conveying": "reversible"}, set())]
        with TemporaryDirectory() as folder:
            for i, (tags, expected) in enumerate(cases):
                with self.subTest(tags=tags):
                    graph = f.create_walk_graph(Path(folder)/str(i), [f.node(x, x, 0) for x in range(4)],
                        [f.way([0, 1]), f.way([1, 2], {"highway": "footway", **tags}), f.way([2, 3])])
                    self.assertEqual(graph.direction_policy, "2")
                    with graph._open() as db:
                        self.assertEqual(set(db.execute("SELECT src,dst FROM edges WHERE src+dst=3")), expected)
                    for start, end in ((1, 2), (2, 1)):
                        self.assertEqual(bool(graph.route(f.point(start, 0), f.point(end, 0))), (start, end) in expected)

    def test_independent_proof_binds_duplicate_snap_ids_and_walk_direction(self):
        from scripts.fixture_checks import graph_path_proof
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE nodes(id INTEGER,lat REAL,lon REAL,snap INTEGER);
                CREATE TABLE edges(src INTEGER,dst INTEGER,length_m REAL);
                INSERT INTO nodes VALUES(1,17.4,78.5,1),(2,17.4,78.5,1),
                                        (3,17.4,78.501,0),(4,17.4,78.501,1);
                INSERT INTO edges VALUES(2,4,106.11),(1,3,106.11);
            """)
            a = {"lat":17.4, "lon":78.5}
            b = {"lat":17.4, "lon":78.501}
            db.execute("UPDATE edges SET length_m=?", (6371008.8*math.radians(.001)*math.cos(math.radians(17.4)),))
            with self.assertRaises(AssertionError):
                graph_path_proof(db, [a,b], a, b)
            db.execute("INSERT INTO edges SELECT 1,4,length_m FROM edges LIMIT 1")
            graph_path_proof(db, [a,b], a, b)
            with self.assertRaises(AssertionError):
                graph_path_proof(db, [b,a], b, a)
            offset = {"lat":17.4, "lon":78.4996}
            graph_path_proof(db, [a,b], offset, b, (60,30))
            with self.assertRaises(AssertionError):
                graph_path_proof(db, [a,b], offset, b, (30,30))

    def test_unrounded_path_and_gaps_each_side_of_distance_caps(self):
        unit = math.degrees(1 / 6371008.8)

        def point(metres):
            return {"lat": 17.35 + metres * unit, "lon": 78.5}

        with TemporaryDirectory() as folder:
            for cap in (600, 1800, 5000):
                length = cap - 19.4
                graph = f.create_walk_graph(Path(folder)/str(cap),
                    [(1, point(0)["lat"], 78.5, {}), (2, point(length)["lat"], 78.5, {})], [f.way([1, 2])])
                for gap, allowed in ((9.6, True), (9.8, False)):
                    with self.subTest(cap=cap, gap=gap):
                        walk, limited = verified_walk(graph, point(-gap), point(length+gap),
                                                      graph.source_digest(), maximum=cap)
                        self.assertEqual(bool(walk), allowed)
                        legacy = multimodal._walk(graph, point(-gap), point(length+gap), cap, 15)
                        self.assertEqual(bool(legacy), allowed)
                        self.assertFalse(limited)
                        if allowed:
                            self.assertEqual(sum(walk[k] for k in ("mapped_distance_m", "origin_snap_m",
                                                                  "destination_snap_m")), cap+1)

    def test_locked_directed_proof_is_incomplete_and_can_be_retried(self):
        with fixture() as (svc, _):
            live_open = walking.WalkingGraph._open
            live_route = walking.WalkingGraph.route
            failing = False

            def arm(graph, *args, **kwargs):
                nonlocal failing
                raw = live_route(graph, *args, **kwargs)
                failing = raw is not None
                return raw

            def locked(graph):
                nonlocal failing
                if failing:
                    failing = False
                    raise sqlite3.OperationalError("database is locked")
                return live_open(graph)

            payload = request(destination=f.point(1, 0), allow_transfer=False)
            with patch.object(walking.WalkingGraph, "route", arm), patch.object(walking.WalkingGraph, "_open", locked):
                result = svc.dispatch("recommend", payload)
                self.assertEqual(result["status"], "partial_no_option")
                self.assertEqual(result["coverage"]["direct_walk_status"], "incomplete")
                self.assertIn("path_proof_incomplete", result["coverage"]["truncation_reasons"])
            self.assertEqual(svc.dispatch("recommend", payload)["journeys"][0]["mode"], "walk")

    def test_legacy_proof_read_failure_is_partial_and_recovers(self):
        from transitsense.walk_to_stops import verify_directed_path

        with fixture() as (svc, _), closing(svc._index("bus")) as db:
            graph = walking.WalkingGraph(svc.walk_dir)

            def cannot_reopen(*args, **kwargs):
                with patch.object(graph, "_open", side_effect=sqlite3.OperationalError("database is locked")):
                    return verify_directed_path(*args, **kwargs)

            args = (db, None, graph, f.point(0, 0), f.point(42, 0), f.NOW)
            with patch.object(multimodal, "verify_directed_path", cannot_reopen):
                r = multimodal.plan_multimodal(*args, bus_only=True)
                self.assertFalse(r["journeys"])
                self.assertTrue(r["coverage"]["search_truncated"])
                self.assertIn("path_proof_incomplete", r["coverage"]["truncation_reasons"])
            with patch.object(walking, "MAX_VISITED", 1):
                r = multimodal.plan_multimodal(*args, bus_only=True)
                self.assertIn("graph_visit_cap", r["coverage"]["truncation_reasons"])
            self.assertEqual(multimodal.plan_multimodal(*args, bus_only=True)["status"], "ok")

    def test_graph_cap_is_partial_and_disconnection_is_distinct(self):
        with fixture() as (svc, _):
            payload = request(destination=f.point(1, 0), allow_transfer=False)
            with patch.object(walking, "MAX_VISITED", 1):
                r = svc.dispatch("recommend", payload)
                self.assertEqual(r["status"], "partial_no_option")
                self.assertIn("graph_visit_cap", r["coverage"]["truncation_reasons"])
                self.assertEqual(r["coverage"]["direct_walk_status"], "incomplete")
                near = svc.dispatch("nearby", dict(mode="bus", include_walk=True, **f.point(0, 0)))
                self.assertTrue(near["search_truncated"])
            self.assertEqual(svc.dispatch("recommend", payload)["status"], "ok")
            disconnected = svc.dispatch("recommend", request(allow_transfer=False))
            self.assertEqual(disconnected["coverage"]["direct_walk_status"], "no_verified_path")
            self.assertFalse(disconnected["coverage"]["search_truncated"])

    def test_mixed_change_rejects_tampered_time_and_entrance(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("B0", 1), ("B1", 20)], [("T", "B0", "B1", "08:05:00", "08:15:00")])
            add_feed(svc, "metro", [("M0", 21), ("M1", 41)], [("U", "M0", "M1", "08:35:00", "08:45:00")])
            f.create_walk_graph(svc.walk_dir, [f.node(x, x, 0) for x in (0, 1, 20, 21, 41, 42)],
                                [f.way([0, 1]), f.way([20, 21]), f.way([41, 42])])
            config = Path(__file__).resolve().parents[1]/"interchanges.example.json"
            route = walking.WalkingGraph.route

            def bad_time(graph, start, end, **kw):
                raw = route(graph, start, end, **kw)
                if raw and kw["max_distance_m"] == 600:
                    raw["estimated_seconds"] = 1
                return raw

            with patch.object(multimodal, "INTERCHANGE_FILE", config):
                self.assertEqual(svc.dispatch("recommend", request())["journeys"][0]["mode"], "mixed")
                with patch.object(walking.WalkingGraph, "route", bad_time):
                    self.assertFalse(svc.dispatch("recommend", request())["journeys"])
                with closing(sqlite3.connect(svc.index_dir/"metro.sqlite3")) as db, db:
                    db.execute("UPDATE stops SET location_type=2 WHERE stop_id='M0'")
                self.assertFalse(svc.dispatch("recommend", request())["journeys"])


def change_fixture(svc, *, duplicates=0, rivals=0, tight=False, delayed=False):
    x = .949 if tight else 1
    stops = [("D", x), ("X", 21), ("Y", 22), ("Z", 42), ("W", 62)]
    t1 = ("10:05:00", "10:15:00") if delayed else ("08:01:24" if tight else "08:05:00", "08:15:00")
    t2 = ("10:24:00", "10:38:00") if delayed else ("08:24:00", "08:38:00")
    trips = [("first", "D", "X", *t1), ("second", "Y", "Z", *t2)]
    for i in range(duplicates):
        stops += [(f"A{i}", x), (f"B{i}", 42)]
        trips += [(f"out{i}", f"A{i}", "W", *t1), (f"in{i}", "W", f"B{i}", *t2)]
    for i in range(rivals):
        stops.append((f"R{i}", 21.5 + i/100))
        trips.append((f"fast{i}", f"R{i}", "Z", "08:20:01", "08:30:00"))
    add_feed(svc, "bus", stops, trips)
    f.create_walk_graph(svc.walk_dir, [f.node(1, 0, 0), f.node(2, x, 0), f.node(3, 21, 0), f.node(4, 22, 0)],
                        [f.way([1, 2]), f.way([3, 4])])
    return request(origin=f.point(0, 0) if tight else exact("D", x),
                   destination=exact("Z", 42), arrive_by=None)


class AutomaticSelectionTests(unittest.TestCase):
    def test_selected_platforms_precede_both_shortlist_and_proof_caps(self):
        for count in (3, 35):
            with self.subTest(count=count), fixture(bus=False, walking=False) as (svc, _):
                payload = change_fixture(svc, duplicates=count)
                result = svc.dispatch("recommend", payload)
                self.assertEqual(result["status"], "ok", result.get("reason"))
                row = result["journeys"][0]
                self.assertEqual([leg["trip_id"] for leg in row["legs"]], ["first", "second"])
                self.assertEqual([w["evidence"]["stop_id"] for w in row["walks"][::2]], ["D", "Z"])
                self.assertEqual(row["transfer"]["kind"], "walking_stop_change")
                if count == 35:
                    self.assertTrue(result["coverage"]["search_truncated"])
                # A co-located stop cannot borrow a permitted exact endpoint.
                wrong = dict(payload, origin=exact("A0", 1), allow_transfer=False)
                self.assertFalse(svc.dispatch("recommend", wrong)["journeys"])

    def test_tight_access_in_both_passes_and_one_second_later(self):
        with fixture(bus=False, walking=False) as (svc, _):
            payload = change_fixture(svc, tight=True)
            result = svc.dispatch("recommend", payload)
            self.assertEqual(result["status"], "ok", result.get("reason"))
            access, change, egress = result["journeys"][0]["walks"]
            self.assertEqual((access["elapsed_seconds"], access["assumed_gap_seconds"]), (84, 0))
            self.assertEqual(access["arrival"], result["journeys"][0]["legs"][0]["departure"])
            self.assertEqual(change["kind"], "transfer")
            self.assertEqual(egress["elapsed_seconds"], 0)
            self.assertGreaterEqual(result["journeys"][0]["transfer"]["buffer_seconds"], 300)
            late = dict(payload, depart_at=(f.NOW+timedelta(seconds=1)).isoformat())
            self.assertFalse(svc.dispatch("recommend", late)["journeys"])

    def test_one_second_short_of_unrounded_walking_change_is_not_catchable(self):
        # A 66.49 m edge plus 2.49 and 3.49 m gaps needs 61 seconds.
        # The old sum of independently rounded parts allowed just 60.
        unit = math.degrees(1 / 6371008.8)
        for slack in (0, 1):
            with self.subTest(connection=360+slack), fixture(bus=False, walking=False) as (svc, _):
                add_feed(svc, "bus", [("D", 1), ("X", 21), ("Y", 22), ("Z", 42)],
                         [("first", "D", "X", "08:05:00", "08:15:00"),
                          ("next", "Y", "Z", f"08:21:0{slack}", "08:39:00")])
                with closing(sqlite3.connect(svc.index_dir/"bus.sqlite3")) as db, db:
                    db.executemany("UPDATE stops SET lat=?,lon=78.521 WHERE stop_id=?",
                                   [(17.4-2.49*unit, "X"), (17.4+(66.49+3.49)*unit, "Y")])
                f.create_walk_graph(svc.walk_dir, [(1, 17.4, 78.521, {}), (2, 17.4+66.49*unit, 78.521, {})],
                                    [f.way([1, 2])])
                ids = dict(origin_id="D", destination_id="Z", depart_at=f.NOW.isoformat())
                points = request(origin=f.point(1, 0), destination=f.point(42, 0), arrive_by=None, allow_transfer=True)
                for method, payload in (
                    ("bus-walk-transfer", dict(ids, transfer_from_id="X", transfer_to_id="Y")),
                    ("auto-bus-walk-transfer", ids),
                    ("auto-point-bus", points),
                    ("recommend", dict(points, origin=exact("D", 1), destination=exact("Z", 42))),
                ):
                    with self.subTest(method=method):
                        result = svc.dispatch(method, payload)
                        self.assertIn(result["status"], ("ok", "no_route", "partial_no_option"), result.get("error"))
                        self.assertEqual(len(result["journeys"]), slack)
                        if slack:
                            tr = result["journeys"][0]["transfer"]
                            self.assertEqual((tr["min_total_seconds"], tr["actual_wait_seconds"]), (361, 300))
                            self.assertEqual(tr["mapped_walk_seconds"]+tr["assumed_gap_seconds"], 61)

    def test_impossible_stop_changes_do_not_spend_graph_budget(self):
        with fixture(bus=False, walking=False) as (svc, _):
            result = svc.dispatch("recommend", change_fixture(svc, rivals=6))
            self.assertEqual(result["status"], "ok", result.get("reason"))
            self.assertEqual(result["journeys"][0]["legs"][1]["trip_id"], "second")
            self.assertEqual(result["coverage"]["walking_changes"]["nested_transfer_graph_checks"], 1)

    def test_walking_changes_state_their_shorter_horizon(self):
        with fixture(bus=False, walking=False) as (svc, _):
            payload = change_fixture(svc, delayed=True)
            result = svc.dispatch("recommend", payload)
            self.assertFalse(result["journeys"])
            self.assertIn("two hours", result["reason"])
            self.assertIn("four hours", result["reason"])
            self.assertNotIn("next 24 hours", result["reason"])
            later = svc.dispatch("recommend", dict(payload, depart_at="2026-12-25T08:06"))
            self.assertEqual(later["status"], "ok")

    def test_dense_service_hint_both_directions_preserves_proof_and_cap(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), fixture(bus=False, walking=False) as (svc, _):
                stops = [(f"P{i}", i) for i in range(1, 11)] + [("T", 42), ("W", 65)]
                trips = [(f"local{i}", f"P{i}", "W", "08:20:00", "08:25:00") for i in range(1, 10)]
                trips += [("only", "P10", "T", "08:20:00", "08:40:00")]
                if reverse:
                    trips = [(key, b, a, dep, arr) for key, a, b, dep, arr in trips]
                random.Random(103).shuffle(trips)
                add_feed(svc, "bus", stops, trips)
                f.create_walk_graph(svc.walk_dir, [f.node(i, i, 0) for i in range(11)], [f.way(list(range(11)))])
                pin, target = f.point(0, 0), exact("T", 42)
                payload = request(origin=target if reverse else pin, destination=pin if reverse else target,
                                  allow_transfer=False, arrive_by=None)
                result = svc.dispatch("recommend", payload)
                self.assertEqual(result["status"], "ok", result.get("reason"))
                row = result["journeys"][0]
                self.assertEqual(row["legs"][0]["trip_id"], "only")
                self.assertEqual(len(row["walks"][int(reverse)]["path"]), 11)
                self.assertTrue(result["coverage"]["search_truncated"])
                side = "egress" if reverse else "access"
                self.assertEqual(result["coverage"][f"candidate_{side}_counts"]["bus"], 5)
                with closing(sqlite3.connect(svc.walk_dir / "walk.sqlite3")) as db, db:
                    db.execute("DELETE FROM edges WHERE dst=10 OR src=10")
                self.assertFalse(svc.dispatch("recommend", payload)["journeys"])

    def test_elapsed_walk_tiebreak_includes_gaps_for_every_pass(self):
        with fixture(bus=False, walking=False) as (svc, _):
            add_feed(svc, "bus", [("A", 1), ("B", .8), ("Z", 41)],
                     [("fixed", "A", "Z", "08:05:00", "08:40:00"),
                      ("exact", "B", "Z", "08:05:00", "08:40:00")])
            with closing(sqlite3.connect(svc.index_dir / "bus.sqlite3")) as db, db:
                db.execute("INSERT INTO frequencies VALUES('exact',29100,29101,600,1)")
            f.create_walk_graph(svc.walk_dir, [f.node(1, 0, 0), f.node(2, 1, 0), f.node(3, .8, 0)],
                                [f.way([1, 2]), f.way([1, 3])])
            for changes in (False, True):
                r = svc.dispatch("recommend", request(origin=f.point(-.4, 0), destination=exact("Z", 41),
                                                      arrive_by=None, allow_transfer=changes))
                self.assertEqual([j["legs"][0]["trip_id"] for j in r["journeys"]], ["exact", "fixed"])
                for row in r["journeys"]:
                    self.assertEqual(row["total_walk_estimated_seconds"], sum(w["elapsed_seconds"] for w in row["walks"]))


class TimetableBoundsTests(unittest.TestCase):
    """Small independent enumeration over known, shuffled fixed departures."""

    def test_early_scan_matches_exhaustive_dated_enumeration(self):
        from test_routing import SCHEMA
        rng = random.Random(103)
        epoch = f.NOW.replace(hour=0)

        # Two-hop network. Distinct routes make all feasible first/last
        # pairs comparable, including an earlier departure overtaken later.
        for case in range(24):
            day = case % 3
            ready = (8*3600, 25*3600, -1800)[day]
            clock = epoch + timedelta(seconds=ready)
            times = []
            for i in range(30):
                start, end = (("A","Z"), ("A","X"), ("X","Z"))[i % 3]
                offset = rng.randrange(-1200, 3600) if i < 9 else rng.randrange(8000, 54000)
                depart = max(0, ready + offset)
                arrival = depart + rng.randrange(100, 1700)
                times.append((str(i), start, end, depart, arrival, rng.randrange(5)==0))
            rng.shuffle(times)
            with self.subTest(case=case), closing(sqlite3.connect(":memory:")) as db:
                db.executescript(SCHEMA)
                db.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261225','20261225')")
                db.executemany("INSERT INTO stops VALUES(?,?,17.4,78.5,NULL,0)", [(s,s) for s in "AXZ"])
                rule = (300, 900, None)[case//3 % 3]
                db.execute("INSERT INTO transfers VALUES('X','X',?,?)", (2 if rule else 3, rule))
                for tid, start, end, dep, arr, blocked in times:
                    db.execute("INSERT INTO routes VALUES(?,?,?)", (tid,tid,tid))
                    db.execute("INSERT INTO trips VALUES(?,?,'S','Z',0)", (tid,tid))
                    db.execute("INSERT INTO stop_times VALUES(?,1,?,?,?,1,?,0)", (tid,start,dep,dep,int(blocked)))
                    db.execute("INSERT INTO stop_times VALUES(?,2,?,?,?,1,0,0)", (tid,end,arr,arr))
                db.commit()
                db.execute("PRAGMA query_only=ON")
                eligible = [t for t in times if not t[5] and ready <= t[3] <= ready+86400]
                direct = [(t[4], 0, t[3], (t[0],)) for t in eligible if t[1:3]==("A","Z")]
                changes = [(b[4], 1, a[3], (a[0],b[0])) for a in eligible for b in eligible
                           if rule and a[2]=="X" and b[1]=="X" and b[3]-a[4]>=rule]
                with search_limits.search(5), patch.object(routing, "EARLY_SCAN_MIN_TRIPS", 1):
                    search_limits.configure_read(db)
                    for transfer in (False, True):
                        possible = sorted(direct + (changes if transfer else []))
                        chosen = [min(group) for group in (direct, changes if transfer else []) if group]
                        ordered = sorted((chosen + [row for row in possible if row not in chosen])[:3])
                        r = routing.plan_journeys(db,"A","Z",clock,limit=3,max_transfers=int(transfer),
                                                  same_stop_only=transfer)
                        self.assertNotIn("_widen", r)
                        self.assertFalse(r.get("same_stop_transfer_search",{}).get("truncated"))
                        expected = [((epoch+timedelta(seconds=arr)).isoformat(), trips)
                                  for arr, _, _, trips in ordered]
                        self.assertEqual([(j["legs"][-1]["arrival"], tuple(l["trip_id"] for l in j["legs"]))
                                          for j in r["journeys"]], expected)

    def test_large_direct_search_checks_full_sequences_only_when_needed(self):
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [(str(i), "A", "Z", "13:00:00", "13:30:00") for i in range(100)]
            trips += [("early", "A", "Z", "08:01:00", "08:18:00")]
            add_feed(svc, "bus", [("A", 1), ("Z", 41)], trips)
            with search_limits.search(5), closing(svc._index("bus")) as db:
                r = routing.plan_journeys(db, "A", "Z", f.NOW, max_transfers=0, limit=1)
                self.assertEqual(r["journeys"][0]["legs"][0]["trip_id"], "early")
                self.assertEqual(set(search_limits.timetable(db)), {"early"})
                more = routing.plan_journeys(db, "A", "Z", f.NOW, max_transfers=0, limit=2)
                self.assertEqual(len(more["journeys"]), 2)
                self.assertIn("13:30", more["journeys"][1]["legs"][0]["arrival"])
            # Suppress an invalid early express and widen to the later service.
            with closing(sqlite3.connect(svc.index_dir/"bus.sqlite3")) as db, db:
                db.execute("UPDATE stop_times SET arrival=departure+5 WHERE trip_id='early' AND sequence=1")
            with search_limits.search(5), closing(svc._index("bus")) as db:
                r = routing.plan_journeys(db, "A", "Z", f.NOW, max_transfers=0, limit=1)
                self.assertIn("13:30", r["journeys"][0]["legs"][0]["arrival"])

    def test_widening_does_not_charge_twice_for_the_same_early_changes(self):
        # Each first trip runs on a separate route. None of the 120 early
        # departures can be caught at X. Only the later change at Y works.
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [(f"first{i}", "A", "X", "08:10:00", "08:30:00") for i in range(100)]
            trips += [(f"next{i}", "X", "Z", "08:32:00", "09:00:00") for i in range(120)]
            trips += [(f"other{i}", "A", "Q", "11:00:00", "11:30:00") for i in range(222)]
            trips += [("later", "A", "Y", "10:30:00", "10:45:00"),
                      ("connection", "Y", "Z", "10:50:00", "11:15:00")]
            add_feed(svc, "bus", [(k, i) for i, k in enumerate("AXYQZ")], trips)
            with closing(sqlite3.connect(svc.index_dir/"bus.sqlite3")) as db, db:
                db.execute("INSERT INTO routes SELECT trip_id,trip_id,trip_id FROM trips")
                db.execute("UPDATE trips SET route_id=trip_id")
            with search_limits.search(60), closing(svc._index("bus")) as db, \
                    patch.object(routing, "POINT_SAME_STOP_SCAN_SECONDS", 60):
                answer = routing.plan_journeys(db, "A", "Z", f.NOW, limit=3, same_stop_only=True)
                self.assertFalse(answer["same_stop_transfer_search"]["truncated"])
                self.assertEqual(answer["same_stop_transfer_search"]["checks"], 12102)
                self.assertEqual([leg["trip_id"] for leg in answer["journeys"][0]["legs"]],
                                 ["later", "connection"])

    def test_later_express_trips_do_not_double_spend_the_same_stop_budget(self):
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [(f"{i:03}-{k}", "A", "X", dep, arr) for i in range(100)
                     for k, (dep, arr) in enumerate((("08:01:00", "11:00:00"), ("08:02:00", "11:01:00"),
                                                     ("10:10:00", "10:40:00"), ("10:11:00", "10:41:00")))]
            trips += [(f"past{i}", "X", "Z", "08:32:00", "09:00:00") for i in range(60)]
            trips += [(f"other{i}", "A", "Q", "11:00:00", "11:30:00") for i in range(64)]
            trips += [("later", "A", "Y", "10:30:00", "10:45:00"),
                      ("connection", "Y", "Z", "10:50:00", "11:15:00")]
            add_feed(svc, "bus", [(k, i) for i, k in enumerate("AXYQZ")], trips)
            with closing(sqlite3.connect(svc.index_dir/"bus.sqlite3")) as db, db:
                db.executemany("INSERT INTO routes VALUES(?,?,?)", [(f"{i:03}", "r", "r") for i in range(100)])
                db.execute("UPDATE trips SET route_id=substr(trip_id,1,3) WHERE trip_id LIKE '___-_'")
            with search_limits.search(60), closing(svc._index("bus")) as db, \
                    patch.object(routing, "POINT_SAME_STOP_SCAN_SECONDS", 60):
                for threshold in (96, 1000):
                    with patch.object(routing, "EARLY_SCAN_MIN_TRIPS", threshold):
                        answer = routing.plan_journeys(db, "A", "Z", f.NOW, limit=3, same_stop_only=True)
                    self.assertFalse(answer["same_stop_transfer_search"]["truncated"])
                    self.assertEqual(answer["same_stop_transfer_search"]["checks"], 12402)
                    self.assertEqual([l["trip_id"] for l in answer["journeys"][0]["legs"]], ["later", "connection"])

    def test_interrupted_widening_retains_verified_journeys(self):
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [(str(i), "A", "Z", "17:00:00", "17:30:00") for i in range(10)]
            trips += [("early", "A", "Z", "08:01:00", "08:18:00")]
            add_feed(svc, "bus", [("A", 1), ("Z", 41)], trips)
            read_times = routing._times_for

            def stop_during_expansion(conn, ids):
                if len(ids) > 1:
                    window.reason = "search_time_budget"
                    conn.execute("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<50000) "
                                 "SELECT sum(x) FROM n").fetchone()
                return read_times(conn, ids)

            for changes in (False, True):
                with self.subTest(changes=changes), search_limits.search(5) as window, \
                        closing(svc._index("bus")) as db, patch.object(routing, "EARLY_SCAN_MIN_TRIPS", 1), \
                        patch.object(routing, "_times_for", stop_during_expansion):
                    result = routing.plan_journeys(db, "A", "Z", f.NOW, max_transfers=int(changes),
                                                   same_stop_only=changes, limit=3)
                    self.assertEqual(result["coverage"]["truncation_reason"], "search_time_budget")
                    self.assertNotIn("_widen", result)
                    self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]], ["early"])
                    if changes:
                        self.assertTrue(result["same_stop_transfer_search"]["truncated"])

    def test_frequency_template_not_excluded_by_endpoint_clock_filter(self):
        with fixture() as (svc, _):
            with closing(sqlite3.connect(svc.index_dir / "bus.sqlite3")) as db, db:
                db.execute("UPDATE stop_times SET arrival=arrival+14400,departure=departure+14400")
                db.execute("INSERT INTO frequencies VALUES('T',29100,29101,600,1)")
            with patch.object(routing, "EARLY_SCAN_MIN_TRIPS", 1), \
                    patch.object(routing, "_early_trips", side_effect=AssertionError):
                result = svc.dispatch("recommend", request(allow_transfer=False))
                self.assertEqual(result["journeys"][0]["legs"][0]["timing_basis"], "frequency_exact")


class IndependentBenchmarkTests(unittest.TestCase):
    def test_real_fixture_accepts_only_consistent_schedule_shape_and_walk_evidence(self):
        from contextlib import ExitStack
        from copy import deepcopy
        import os
        from scripts import benchmark_routing as benchmark

        with fixture() as (svc, _), ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {
                "TRANSITSENSE_INDEX_DIR": str(svc.index_dir), "TRANSITSENSE_WALK_DIR": str(svc.walk_dir),
                "TRANSITSENSE_SHAPE_DIR": str(svc.shape_dir),
            }))
            ref = benchmark.Reference(stack, Path(__file__).resolve().parents[1] / benchmark.MAP)
            case = dict(id="positive", kind="two_pins", split="dev", ceiling=1800,
                        payload=request(allow_transfer=False, arrive_by=(f.NOW+timedelta(seconds=1)).isoformat()))
            row = benchmark.collect(svc, case)
            result = benchmark.score(ref, case, row)
            self.assertTrue(result["ranking"] and result["success"] and result["within_witness"])
            self.assertEqual(result["invalid"], 0)
            self.assertFalse(result["recommended"])
            ref_walk = ref.path(case["payload"]["origin"], ref.stops["B0"], 1800)
            self.assertGreater(ref_walk, 0)
            self.assertIsNone(ref.path(case["payload"]["origin"], ref.stops["B1"], 5000))

            # Make one false claim at a time. No planner call supplies an
            # expected answer to the independent verifier.
            for name, mutate in (
                ("service", lambda j: j["legs"][0].update(service_date="2036-12-25")),
                ("boarding", lambda j: j["legs"][0].update(from_stop_id="B1")),
                ("direction", lambda j: j["legs"][0].update(direction_id=1)),
                ("from", lambda j: j["walks"][0]["from"].update(lat=17.3)),
                ("to", lambda j: j["walks"][-1]["to"].update(lon=78.6)),
                ("platform", lambda j: j["walks"][0]["to"].update(stop_id="B1")),
                ("stop order", lambda j: j["legs"][0]["geometry"]["points"].reverse()),
                ("shape", lambda j: j["legs"][0]["geometry"]["path"].reverse()),
                ("walking", lambda j: j["walks"][0]["path"].reverse()),
                ("duration", lambda j: j["walks"][-1].update(elapsed_seconds=1)),
                ("deadline", lambda j: j.update(scheduled_deadline_status="not_requested")),
                ("empty window", lambda j: j.update(arrival_window=[])),
                ("missing time", lambda j: j.pop("total_elapsed_seconds")),
            ):
                with self.subTest(claim=name):
                    damaged = deepcopy(row)
                    mutate(damaged["result"]["journeys"][0])
                    rejected = benchmark.score(ref, case, damaged)
                    self.assertEqual(rejected["invalid"], 1)
                    self.assertFalse(rejected["ranking"])
                    self.assertFalse(rejected["success"])

            for name, mutate in (
                ("late", lambda r: r.update(recommended_index=0)),
                ("selection", lambda r: r.update(selected=1)),
                ("decision", lambda r: r["decision"].update(recommended_index=0)),
                ("status", lambda r: r.update(status="no_route")),
                ("scope", lambda r: r["destination"].update(lat=17.35)),
                ("live", lambda r: r.update(live_requested=True)),
            ):
                with self.subTest(response=name):
                    damaged = deepcopy(row)
                    mutate(damaged["result"])
                    rejected = benchmark.score(ref, case, damaged)
                    self.assertFalse(rejected["scope"])
                    self.assertFalse(rejected["ranking"])
                    self.assertFalse(rejected["success"])

    def test_benchmark_rejects_contradictory_wait_and_reordered_arrival_ties(self):
        from contextlib import ExitStack
        from copy import deepcopy
        import os
        from scripts import benchmark_routing as benchmark

        with fixture() as (svc, _), ExitStack() as stack:
            # A direct journey, a longer access walk to another direct bus,
            # and a change at X all have the same dated arrival at B1.
            with closing(sqlite3.connect(svc.index_dir/"bus.sqlite3")) as db, db:
                for key, x in (("X", 20), ("B2", 0), ("S", -30)):
                    p = f.point(x, 0)
                    db.execute("INSERT INTO stops VALUES(?,?,?,?,NULL,0)", (key, key, p["lat"], p["lon"]))
                for key, a, b, start, end in (("a", "B0", "X", 60, 600), ("b", "X", "B1", 960, 1500),
                                              ("c", "B2", "B1", 300, 1500), ("d", "S", "B0", 60, 600),
                                              ("e", "B2", "B1", 1140, 1800)):
                    db.execute("INSERT INTO trips SELECT ?,route_id,service_id,headsign,0 FROM trips "
                               "WHERE trip_id='T'", (key,))
                    db.executemany("INSERT INTO stop_times VALUES(?,?,?,?,?,1,0,0)",
                                   [(key, 1, a, 28800+start, 28800+start), (key, 2, b, 28800+end, 28800+end)])
            stack.enter_context(patch.dict(os.environ, {
                "TRANSITSENSE_INDEX_DIR": str(svc.index_dir), "TRANSITSENSE_WALK_DIR": str(svc.walk_dir),
                "TRANSITSENSE_SHAPE_DIR": str(svc.shape_dir),
            }))
            ref = benchmark.Reference(stack, Path(__file__).resolve().parents[1] / benchmark.MAP)
            payload = request(origin=exact("B0", 1), destination=exact("B1", 41), allow_transfer=True, arrive_by=None)
            case = dict(id="ties", kind="same_change", split="dev", ceiling=1500, payload=payload)
            row = benchmark.collect(svc, case)
            clean = benchmark.score(ref, case, row)
            self.assertTrue(clean["ranking"], clean["errors"])
            self.assertEqual([j["legs"][0]["trip_id"] for j in row["result"]["journeys"][:3]], ["T", "c", "a"])
            for alternate in (1, 2):
                changed = deepcopy(row)
                options = changed["result"]["journeys"]
                options[0], options[alternate] = options[alternate], options[0]
                self.assertFalse(benchmark.score(ref, case, changed)["ranking"])
            for key, value in (("actual_minimum_wait_seconds", 0), ("min_transfer_seconds", 900),
                               ("from_mode", "metro"), ("arrival", f.NOW.isoformat())):
                changed = deepcopy(row)
                changed["result"]["journeys"][2]["transfer"][key] = value
                self.assertEqual(benchmark.score(ref, case, changed)["invalid"], 1)
            case["payload"] = dict(payload, origin=exact("S", -30))
            row = benchmark.collect(svc, case)
            self.assertEqual(row["result"]["journeys"][0]["transfer"]["kind"], "walking_stop_change")
            self.assertTrue(benchmark.score(ref, case, row)["ranking"])
            for key in ("actual_wait_seconds", "actual_connection_seconds", "min_total_seconds",
                        "assumed_gap_seconds", "mapped_walk_seconds"):
                changed = deepcopy(row)
                changed["result"]["journeys"][0]["transfer"][key] += 1
                self.assertEqual(benchmark.score(ref, case, changed)["invalid"], 1)

    def test_benchmark_binds_nearby_selection_to_the_board_and_dated_occurrences(self):
        from contextlib import ExitStack
        from copy import deepcopy
        import os
        from scripts import benchmark_routing as benchmark

        with fixture() as (svc, _), ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {
                "TRANSITSENSE_INDEX_DIR": str(svc.index_dir), "TRANSITSENSE_WALK_DIR": str(svc.walk_dir),
                "TRANSITSENSE_SHAPE_DIR": str(svc.shape_dir),
            }))
            ref = benchmark.Reference(stack, Path(__file__).resolve().parents[1] / benchmark.MAP)
            case = dict(id="nearby", kind="nearby", split="dev", ceiling=1500,
                        nearby=dict(f.point(0, 0), mode="bus", limit=10, include_walk=True),
                        payload=request(origin=exact("B0", 1), destination=exact("B1", 41),
                                        allow_transfer=False, arrive_by=None))
            row = benchmark.collect(svc, case)
            self.assertTrue(benchmark.score(ref, case, row)["success"])
            for mutate in (lambda r: r["board"].update(stop_name="Somewhere else"),
                           lambda r: r["board"]["departures"][0].update(departure=f.NOW.isoformat()),
                           lambda r: r["board"]["departures"].append(r["board"]["departures"][0]),
                           lambda r: r["lookup"]["candidates"][0].update(distance_m=0),
                           lambda r: r["lookup"]["candidates"].clear(),
                           lambda r: r["lookup"].update(status="unavailable")):
                damaged = deepcopy(row)
                mutate(damaged)
                rejected = benchmark.score(ref, case, damaged)
                self.assertFalse(rejected["lookup"])
                self.assertFalse(rejected["success"])

    def test_nested_limits_and_nearest_rank_percentile(self):
        from scripts import benchmark_routing as benchmark
        self.assertTrue(benchmark.time_limit({"walking_changes": {
            "truncation_reasons": ["stop_pair_cap", "soft_time_budget"]}}))
        self.assertFalse(benchmark.time_limit({"truncation_reason": "same_stop_transfer_check_budget"}))
        self.assertTrue(benchmark.time_limit({"truncation_reason": "search_time_budget"}))
        case = dict(id="control", kind="short", split="dev", ceiling=100, payload=request(allow_transfer=False))
        sample = benchmark.score(None, case, dict(elapsed_ms=1, result={}, lookup=None))
        report = benchmark.summary([dict(sample, ms=i) for i in range(1, 21)])
        self.assertEqual((report["median_ms"], report["p95_ms"], report["coverage"]), (10.5, 19, 0))


class SearchReliabilityTests(unittest.TestCase):
    def test_route_catalog_can_be_used_without_authorizing_empty_or_damaged_service(self):
        with fixture() as (svc, _), patch.object(svc, "_fetch", side_effect=AssertionError) as fetch:
            path = svc.index_dir / "bus.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM stop_times")
                route = db.execute("SELECT route_id FROM routes LIMIT 1").fetchone()[0]
            with closing(svc._index("bus", catalog_only=True)) as db:
                self.assertFalse(gtfs.has_schedule_tables(db))
            self.assertEqual(svc.dispatch("recommend", request())["status"], "unavailable")
            self.assertEqual(svc.dispatch("map-snapshot", {"mode": "bus", "live": True,
                             "route_ids": ["UNKNOWN"]})["status"], "invalid_request")
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DROP TABLE trips")
            self.assertEqual(svc.dispatch("map-snapshot", {"mode": "bus", "live": True,
                             "route_ids": [route]})["status"], "unavailable")
            fetch.assert_not_called()

    def test_graph_limit_is_instance_local_without_a_filesystem_constructor(self):
        from test_access_points import MemoryGraph

        first, second = MemoryGraph(), MemoryGraph()
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        a, b = (dict(lat=x, lon=y) for x, y in first.points[:2])
        with patch.object(walking, "MAX_VISITED", 1):
            self.assertIsNone(first.route(a, b))
        self.assertEqual(first.last_limit, "graph_visit_cap")
        self.assertIsNone(second.last_limit)
        self.assertIsNotNone(first.route(a, b))
        self.assertIsNone(first.last_limit)

    def test_optional_schedule_corruption_and_private_configuration(self):
        with fixture() as (svc, _):
            metro = svc.index_dir / "metro.sqlite3"
            with closing(sqlite3.connect(metro)) as db, db:
                db.execute("CREATE TABLE metadata(key TEXT, value TEXT)")
                db.execute("INSERT INTO metadata VALUES('mode','metro')")
            self.assertEqual(svc.dispatch("recommend", request())["status"], "ok")
            self.assertEqual(svc.dispatch("recommend", request(transport="metro"))["status"], "unavailable")
            add_feed(svc, "metro", [("M", 1), ("N", 41)], [("M", "M", "N", "08:10:00", "08:28:00")])
            config = svc.index_dir / "private.json"
            original = Path.stat

            def inaccessible(path, *args, **kwargs):
                if path == config:
                    raise PermissionError("local private configuration")
                return original(path, *args, **kwargs)

            with patch.object(multimodal, "INTERCHANGE_FILE", config), patch.object(Path, "stat", inaccessible):
                for kwargs in ({}, {"transport": "bus", "allow_transfer": False}):
                    result = svc.dispatch("recommend", request(**kwargs))
                    self.assertEqual(result["status"], "ok")
                    self.assertTrue(any(j["mode"] == "bus" for j in result["journeys"]))
                    self.assertNotIn("private.json", str(result))
            for path in (metro, svc.shape_dir / "bus-shapes.sqlite3"):
                path.with_name(path.name + "-wal").write_bytes(b"not quiescent")
            result = svc.dispatch("recommend", request())
            self.assertEqual([j["mode"] for j in result["journeys"]], ["bus"])
            self.assertNotIn("path", result["journeys"][0]["legs"][0]["geometry"])

    def test_busy_shape_and_schedule_return_promptly_then_recover(self):
        with fixture() as (svc, _):
            for path in (svc.shape_dir/"bus-shapes.sqlite3", svc.index_dir/"bus.sqlite3"):
                with self.subTest(source=path.name), closing(sqlite3.connect(path)) as lock:
                    lock.execute("BEGIN EXCLUSIVE")
                    start = time.monotonic()
                    result = svc.dispatch("recommend", request())
                    self.assertLess(time.monotonic()-start, 2.5)
                    if path.parent == svc.index_dir:
                        self.assertEqual(result["status"], "unavailable")
                    else:
                        self.assertEqual(result["journeys"][0]["legs"][0]["geometry"]["type"],
                                         "stop_sequence_schematic")
                    lock.rollback()
                    again = svc.dispatch("recommend", request())
                    self.assertEqual(again["journeys"][0]["legs"][0]["geometry"]["type"], "gtfs_shape")

    def test_expired_search_and_cancel_do_not_start_more_work(self):
        with fixture() as (svc, _):
            with patch.object(multimodal, "SEARCH_BUDGET_SECONDS", 0), \
                    patch.object(svc, "_walking_changes", side_effect=AssertionError), \
                    patch("transitsense.point_bus_auto._shortlist", side_effect=AssertionError), \
                    patch.object(multimodal, "_inactive_calendar", side_effect=AssertionError):
                result = svc.dispatch("recommend", request())
                self.assertEqual(result["status"], "partial_no_option")
                self.assertIn("search_time_budget", result["coverage"]["truncation_reasons"])
                self.assertEqual(result["coverage"]["mapped_walk_checks"], 0)
            with search_limits.cancel_when(lambda: True):
                result = svc.dispatch("recommend", request())
                self.assertEqual(result["status"], "partial_no_option")
                self.assertIn("request_cancelled", result["coverage"]["truncation_reasons"])
            self.assertIsNone(search_limits.stopped())
            self.assertEqual(svc.dispatch("recommend", request())["status"], "ok")

    def test_cancel_during_discovery_preserves_a_previously_verified_walk(self):
        def interrupt(conn, *args, **kwargs):
            window.reason = "request_cancelled"
            conn.execute("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<50000) "
                         "SELECT sum(x) FROM n").fetchone()
            raise AssertionError("Missing SQLite progress callback")

        with fixture() as (svc, _), search_limits.search(5) as window, \
                closing(svc._index("bus")) as db, patch("transitsense.point_bus_auto._shortlist", interrupt):
            result = multimodal.plan_multimodal(db, None, walking.WalkingGraph(svc.walk_dir),
                                               f.point(0, 0), f.point(1, 0), f.NOW, automatic=True, direct_walk=True)
            self.assertIn("request_cancelled", result["coverage"]["truncation_reasons"])
            self.assertEqual([j["mode"] for j in result["journeys"]], ["walk"])

    def test_verified_shapes_get_bounded_output_time_after_search_stops(self):
        # Consume the time budget after the first pass has proved a bus
        # journey. Only presentation of that result may continue.
        with fixture() as (svc, _), patch.object(search_limits, "time") as clock:
            for overrun, closed, expected in ((.01, False, "gtfs_shape"),
                                              (1., False, "stop_sequence_schematic"),
                                              (.01, True, "stop_sequence_schematic")):
                clock.monotonic.return_value = 100.
                def elapsed(*args):
                    clock.monotonic.return_value += multimodal.SEARCH_BUDGET_SECONDS + overrun
                    self.assertEqual(search_limits.stopped(), "search_time_budget")
                    self.assertEqual(search_limits.read_timeout(), 0.)
                    return None

                with self.subTest(overrun=overrun, closed=closed), \
                        search_limits.cancel_when(lambda: closed and clock.monotonic() > 100.), \
                        patch.object(svc, "_walking_changes", elapsed):
                    result = svc.dispatch("recommend", request(allow_transfer=True))
                    self.assertIn("search_time_budget", result["coverage"]["truncation_reasons"])
                    self.assertEqual(result["recommended_index"], 0)
                    leg, = result["journeys"][0]["legs"]
                    self.assertEqual(leg["geometry"]["type"], expected)
                    self.assertEqual(leg["arrival"], "2026-12-25T08:25:00+05:30")
                self.assertIsNone(search_limits.stopped())

    def test_output_grace_respects_outer_deadline_and_does_not_reopen_search(self):
        with patch.object(search_limits, "time") as clock:
            clock.monotonic.return_value = 0.
            with search_limits.search(2), search_limits.search(1, shape_grace=5):
                self.assertFalse(search_limits.shapes_stopped())
                clock.monotonic.return_value = 1.1
                self.assertEqual(search_limits.stopped(), "search_time_budget")
                self.assertFalse(search_limits.shapes_stopped())
                self.assertEqual(search_limits.stopped(), "search_time_budget")
                clock.monotonic.return_value = 2.
                self.assertTrue(search_limits.shapes_stopped())

    def test_shape_prefilter_keeps_long_crossings_and_strict_lateral_threshold(self):
        from transitsense import shape_geometry as shapes

        a, b = (17.4, 78.46), (17.4, 78.54)
        inside = (17.4 + 99.999 / 111195, 78.50)
        outside = (17.4 + 100.001 / 111195, 78.50)
        aligned = shapes._alignment([a, b], [a, inside, b])
        self.assertAlmostEqual(aligned[1][3], .5)
        self.assertIsNone(shapes._alignment([a, b], [a, outside, b]))
        with patch.object(search_limits, "shapes_stopped", side_effect=[False, True]):
            self.assertIsNone(shapes._alignment([a, b], [a, inside, b]))

    def test_optional_graph_read_error_keeps_exact_stop_service(self):
        with fixture() as (svc, _), patch.object(multimodal, "snap_id", side_effect=OSError):
            result = svc.dispatch("recommend", request(origin=exact("B0", 1), destination=exact("B1", 41),
                                                       allow_transfer=False))
            self.assertIn("walking_read_failed", result["coverage"]["truncation_reasons"])
            self.assertEqual(result["journeys"][0]["legs"][0]["trip_id"], "T")

    def test_zero_transfer_budget_skips_timetable_loading(self):
        with fixture() as (svc, _), closing(svc._index("bus")) as conn:
            queries = []
            conn.set_trace_callback(queries.append)
            with patch.object(routing, "POINT_SAME_STOP_SCAN_SECONDS", 0):
                result = routing.plan_journeys(conn, "B0", "B1", f.NOW, same_stop_only=True)
            self.assertTrue(result["same_stop_transfer_search"]["truncated"])
            self.assertFalse(any("stop_times" in q or "transfers" in q for q in queries))

    def test_transaction_cache_is_bounded_and_connection_local(self):
        with fixture() as (svc, _), search_limits.search(5) as window, \
                closing(svc._index("bus")) as first, closing(svc._index("bus")) as second:
            queries = []
            first.set_trace_callback(queries.append)
            self.assertEqual(first.execute("PRAGMA query_only").fetchone()[0], 1)
            first_times = routing._times_for(first, ["T"])
            self.assertEqual(len(first_times["T"]), 2)
            self.assertFalse(search_limits.timetable(second))
            queries.clear()
            self.assertEqual(tuple(first_times["T"]), tuple(routing._times_for(first, ["T"])["T"]))
            self.assertFalse(queries)
            window.remaining_rows = 1
            self.assertEqual(len(routing._times_for(second, ["T"])["T"]), 2)
            self.assertFalse(search_limits.timetable(second))
            with search_limits.search(50) as nested:
                self.assertEqual(window.end, nested.end)

    def test_progress_callback_interrupts_work_and_resources_are_restored(self):
        with fixture() as (svc, _), search_limits.search(5) as window, closing(svc._index("bus")) as db:
            window.reason = "request_cancelled"
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<50000) "
                           "SELECT sum(x) FROM n").fetchone()
            self.assertEqual(db.execute("SELECT count(*) FROM trips").fetchone()[0], 1)
