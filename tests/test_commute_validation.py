"""Counterexamples on fictional timetables and the offline comparison contract."""
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sqlite3
import unittest

from scripts import check_commute_gtfs as original
from scripts import check_routing_differential as differential
from scripts import validate_commutes as validation
from scripts.commute_reference import CommuteReference, DATES, PLAN, WINDOWS
from scripts.routing_reference import digest
from test_recommend import add_feed
from test_routing_reliability import exact
import test_v11_walk_multimodal as f
from test_v70_point_api import fixture, request
from transitsense import multimodal, places, point_bus_auto, routing, search_limits, walking


@contextmanager
def cluster(scenario, reverse=False, *, broken=False):
    """Five nearby stops and a sixth reachable stop on a single mapped street."""
    with fixture(bus=False, walking=False) as (svc, _):
        stops = [(f"P{i}", i) for i in range(1, 7)] + [("T", 42)]
        early = ("07:00:00", "07:15:00")
        normal = ("08:20:00", "08:40:00")
        near = early if scenario in {"departed", "tomorrow", "overnight"} else normal
        if scenario == "unreachable":
            near = ("08:00:01", "08:12:00")
        far = ("32:20:00", "32:40:00") if scenario == "overnight" else normal
        trips = [(f"r{i}", f"P{i}", "T", *(near if i < 6 else far)) for i in range(1, 7)]
        if reverse:
            trips = [(name, b, a, d, t) for name, a, b, d, t in trips]
        add_feed(svc, "bus", stops, trips)
        with closing(sqlite3.connect(svc.index_dir / "bus.sqlite3")) as db, db:
            if scenario == "tomorrow":
                db.execute("UPDATE calendar SET end_date='20261226'")
            if scenario in ("expired", "overnight", "removed", "added"):
                db.execute("INSERT INTO calendar VALUES('other',1,1,1,1,1,1,1,'20261224','20261224')")
                if scenario == "removed":
                    db.execute("UPDATE calendar SET end_date='20261225' WHERE service_id='other'")
                    db.execute("INSERT INTO calendar_dates VALUES('other','20261225',2)")
                if scenario == "overnight":
                    db.execute("UPDATE trips SET service_id='other' WHERE trip_id='r6'")
                elif scenario == "added":
                    db.execute("UPDATE calendar SET end_date='20261224',start_date='20261224'")
                    db.execute("UPDATE trips SET service_id='other' WHERE trip_id='r6'")
                    db.execute("INSERT INTO calendar_dates VALUES('other','20261225',1)")
                else:
                    db.execute("UPDATE trips SET service_id='other' WHERE trip_id!='r6'")
            if scenario == "forbidden":
                db.execute("UPDATE stop_times SET pickup_type=1 WHERE trip_id='r6' AND sequence=1")
            if scenario in ("past_headway", "active_headway"):
                # Template stop times alone do not determine service. Only the
                # far platform still has any boardable run on this date.
                db.execute("INSERT INTO frequencies SELECT trip_id,21600,25200,600,1 FROM trips "
                           "WHERE trip_id!='r6'")
                if scenario == "active_headway":
                    db.execute("UPDATE stop_times SET departure=departure-7200, arrival=arrival-7200 "
                               "WHERE trip_id='r6'")
                    db.execute("INSERT INTO frequencies VALUES('r6',30000,30600,600,1)")
        ids = list(range(6 if broken else 7))
        f.create_walk_graph(svc.walk_dir, [f.node(i, i, 0) for i in ids], [f.way(ids)])
        p, target = f.point(0, 0), exact("T", 42)
        yield svc, request(origin=target if reverse else p, destination=p if reverse else target,
                           allow_transfer=False, arrive_by=None)


class TimedShortlistTests(unittest.TestCase):
    def test_runnable_occurrence_survives_the_five_stop_cap(self):
        for scenario in ("departed", "expired", "removed", "added", "overnight", "tomorrow"):
            for reverse in (False, True):
                with self.subTest(scenario=scenario, reverse=reverse), cluster(scenario, reverse) as (svc, q):
                    result = svc.dispatch("recommend", q)
                    self.assertEqual(result["status"], "ok")
                    best = result["journeys"][0]
                    self.assertEqual(best["legs"][0]["trip_id"], "r6")
                    self.assertEqual(best["legs"][0]["service_date"],
                                     "2026-12-24" if scenario == "overnight" else "2026-12-25")
                    self.assertEqual(len(best["walks"][int(reverse)]["path"]), 7)
                    side = "egress" if reverse else "access"
                    self.assertEqual(result["coverage"][f"candidate_{side}_counts"]["bus"], 5)
                    self.assertIn(side + "_candidate_cap", result["coverage"]["truncation_reasons"])
                    self.assertLessEqual(result["coverage"]["direct_schedule_checks"], 36)
                    self.assertLessEqual(result["coverage"]["mapped_walk_checks"], 40)

    def test_frequency_windows_are_distinct_from_template_times(self):
        for scenario in ("past_headway", "active_headway"):
            for reverse in (False, True):
                with self.subTest(scenario=scenario, reverse=reverse), cluster(scenario, reverse) as (svc, q):
                    result = svc.dispatch("recommend", q)
                    self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]], ["r6"])
                    if scenario == "active_headway":
                        self.assertEqual(result["journeys"][0]["legs"][0]["timing_basis"], "frequency_exact")
                    self.assertTrue(result["coverage"]["search_truncated"])

    def test_five_unreachable_departures_do_not_hide_catchable_sixth_stop(self):
        with cluster("unreachable") as (svc, q):
            result = svc.dispatch("recommend", q)
            self.assertEqual(result["status"], "ok")
            self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]], ["r6"])

    def test_no_connection_without_directed_access_or_service(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), cluster("expired", reverse, broken=True) as (svc, q):
                self.assertFalse(svc.dispatch("recommend", q)["journeys"])

    def test_exact_platform_survives_sql_overflow_only_if_eligible(self):
        for scenario in ("normal", "forbidden"):
            for reverse in (False, True):
                with self.subTest(scenario=scenario, reverse=reverse), cluster(scenario, reverse) as (svc, q):
                    q["destination" if reverse else "origin"] = exact("P6", 6)
                    with patch.object(point_bus_auto, "MAX_SQL_STOPS", 3):
                        result = svc.dispatch("recommend", q)
                    self.assertIn(("egress" if reverse else "access") + "_sql_cap",
                                  result["coverage"]["truncation_reasons"])
                    self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]],
                                     [] if scenario == "forbidden" else ["r6"])

    def test_overflow_never_assigns_a_substitute_to_a_pin(self):
        with cluster("normal") as (svc, q), patch.object(point_bus_auto, "MAX_SQL_STOPS", 3):
            result = svc.dispatch("recommend", q)
            self.assertEqual(result["status"], "partial_no_option")
            self.assertIsNone(result["recommended_index"])

    def test_partial_deadline_decision_preserves_late_options_and_discloses_scope(self):
        with cluster("normal") as (svc, q):
            result = svc.dispatch("recommend", dict(q, arrive_by="08:18"))
            self.assertTrue(result["coverage"]["search_truncated"])
            self.assertTrue(result["journeys"])
            self.assertIsNone(result["recommended_index"])
            self.assertIn("incomplete", result["decision"]["reason"].lower())
            self.assertEqual(result["decision"]["reason"], result["reason"])
            self.assertTrue(result["decision"]["next_step"])

    def test_complete_late_reply_does_not_gain_a_partial_warning(self):
        with fixture() as (svc, _):
            result = svc.dispatch("recommend", request(origin=exact("B0", 1), destination=exact("B1", 41),
                                                       arrive_by="08:10", allow_transfer=False))
            self.assertFalse(result["coverage"]["search_truncated"])
            self.assertTrue(result["journeys"])
            self.assertIsNone(result["recommended_index"])
            self.assertNotIn("incomplete", result["reason"].lower())


class BusyStopTests(unittest.TestCase):
    def test_optional_walk_timeout_preserves_a_selected_direct_bus_and_deadline(self):
        for deadline in (None, "08:01"):
            with self.subTest(deadline=deadline), cluster("normal") as (svc, q), \
                    patch.object(search_limits, "time") as clock:
                clock.monotonic.return_value = 100.
                route = walking.WalkingGraph.route

                def slow_route(*args, **kwargs):
                    path = route(*args, **kwargs)
                    clock.monotonic.return_value += multimodal.SEARCH_BUDGET_SECONDS + .01
                    return path

                q.update(origin=exact("P6", 6), arrive_by=deadline)
                with patch.object(walking.WalkingGraph, "route", slow_route):
                    result = svc.dispatch("recommend", q)
                cov = result["coverage"]
                self.assertIn("search_time_budget", cov["truncation_reasons"])
                self.assertEqual(cov["direct_schedule_checks"], 1)
                self.assertEqual(cov["mapped_walk_checks"], 1)
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["recommended_index"], None if deadline else 0)
                self.assertEqual([j["legs"][0]["trip_id"] for j in result["journeys"]], ["r6"])
                self.assertIn("incomplete", result["reason"].lower())
                for walk in result["journeys"][0]["walks"]:
                    self.assertEqual((walk["type"], walk["path"], walk["elapsed_seconds"]),
                                     ("exact_indexed_stop", [], 0))

    def test_selected_service_searched_once_and_never_started_after_cancellation(self):
        with cluster("normal") as (svc, q), patch.object(routing, "plan_journeys",
                                                       wraps=routing.plan_journeys) as plan:
            q.update(origin=exact("P6", 6))
            with search_limits.cancel_when(lambda: True):
                cancelled = svc.dispatch("recommend", q)
            self.assertIn("request_cancelled", cancelled["coverage"]["truncation_reasons"])
            plan.assert_not_called()
            result = svc.dispatch("recommend", q)
            self.assertEqual(result["status"], "ok")
            calls = [call for call in plan.call_args_list if call.args[1:3] == ("P6", "T")]
            self.assertEqual(len(calls), 1)
            self.assertEqual(plan.call_count, result["coverage"]["direct_schedule_checks"])

    def test_direct_scan_reads_only_eligible_trips_and_keeps_repeated_boardings(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE stop_times(trip_id TEXT, stop_id TEXT, departure INTEGER, arrival INTEGER)")
            db.execute("CREATE INDEX lookup ON stop_times(stop_id,trip_id)")
            ids = [f"k{i:04}" for i in range(routing.CHUNK + 1)]
            trips = {i: routing.Trip(i, "R", "S", None, 0) for i in ids}
            db.executemany("INSERT INTO stop_times VALUES(?,'A',7201,7201)", [(i,) for i in ids])
            db.executemany("INSERT INTO stop_times VALUES('unrelated','A',100,100)", [()] * 1000)
            db.execute("INSERT INTO stop_times VALUES(?,'A',7200,7200)", (ids[-1],))
            db.execute("INSERT INTO stop_times VALUES(?,'Z',400,400)", (ids[0],))
            seen = []

            def collect(cursor, row):
                seen.append(row[0])
                return row

            db.row_factory = collect
            args = (db, "A", "Z", trips, {"S": [(None, 0)]}, 0, 7200)
            self.assertEqual(set(routing._early_trips(*args, False)), {ids[-1]})
            self.assertEqual(len(seen), len(ids) + 1)
            self.assertNotIn("unrelated", seen)
            self.assertEqual(set(routing._early_trips(*args, True)), {ids[0], ids[-1]})

    def test_interrupted_hint_retains_original_order_and_records_partial(self):
        with cluster("expired") as (svc, query), closing(svc._index("bus")) as db:
            ids = [f"P{i}" for i in range(1, 7)]
            budget = multimodal._WorkBudget()
            args = (db, ids, "T", "access", budget, query["origin"], f.NOW)
            db.set_progress_handler(lambda: 1, 1)
            self.assertEqual(multimodal._prioritize_connections(*args), ids)
            self.assertIn("stop_pair_lookup_unavailable", budget.reasons)
            db.set_progress_handler(None, 0)
            self.assertEqual(multimodal._prioritize_connections(*args)[:3], ["P1", "P2", "P6"])


class EarlyJourneyTests(unittest.TestCase):
    """A slow optional walk cannot invalidate an already reachable ride."""
    @contextmanager
    def corridor(self, change=False, reverse=False, missed=False):
        with fixture(bus=False, walking=False) as (svc, _):
            trips = [("b", "P2", "T", "08:30:00", "08:50:00")]
            if change:
                trips.extend([("a", "P1", "X", "08:06:00", "08:15:00"),
                              ("c", "X", "T", "08:20:00", "08:40:00")])
            else:
                trips.append(("a", "P1", "T", "08:00:30" if missed else "08:06:00", "08:40:00"))
            if reverse:
                trips = [(trip, b, a, d, t) for trip, a, b, d, t in trips]
            add_feed(svc, "bus", [("P1", 1), ("P2", 2), ("X", 21), ("T", 41)], trips)
            f.create_walk_graph(svc.walk_dir, [f.node(i, i, 0) for i in (0, 1, 2, 41, 42)],
                                [f.way([0, 1, 2]), f.way([41, 42])])
            yield svc

    def delayed(self, svc, query):
        route = walking.WalkingGraph.route
        slow = []
        with patch.object(search_limits, "time") as clock:
            clock.monotonic.return_value = 100.

            def walking_route(graph, a, b, **kw):
                path = route(graph, a, b, **kw)
                if any(p["lon"] == f.point(2, 0)["lon"] for p in (a, b)):
                    slow.append(True)
                    clock.monotonic.return_value += multimodal.SEARCH_BUDGET_SECONDS + .01
                return path

            with patch.object(walking.WalkingGraph, "route", walking_route):
                answer = svc.dispatch("recommend", query)
        self.assertEqual(slow, [True])
        self.assertIn("search_time_budget", answer["coverage"]["truncation_reasons"])
        self.assertIn("incomplete" if answer["journeys"] else "partial", answer["reason"].lower())
        return answer

    def test_first_mapped_bus_pair_survives_a_slow_alternative(self):
        for reverse, two_pins in ((False, False), (True, False), (False, True)):
            for deadline in (None, "08:01"):
                with self.subTest(reverse=reverse, two_pins=two_pins, deadline=deadline), \
                        self.corridor(reverse=reverse) as svc:
                    near = f.point(0, 0)
                    far = f.point(42, 0) if two_pins else exact("T", 41)
                    q = request(origin=far if reverse else near, destination=near if reverse else far,
                                allow_transfer=False, arrive_by=deadline)
                    expected = svc.dispatch("recommend", q)["journeys"][0]
                    self.assertEqual(expected["legs"][0]["trip_id"], "a")
                    actual = self.delayed(svc, q)
                    self.assertEqual(actual["coverage"]["direct_schedule_checks"], 1)
                    self.assertEqual(actual["recommended_index"], 0 if not deadline else None)
                    self.assertEqual(len(actual["journeys"]), 1)
                    first = actual["journeys"][0]
                    self.assertEqual(first["legs"][0]["trip_id"], "a")
                    self.assertEqual(first["arrival_window"], expected["arrival_window"])
                    self.assertEqual(first["walks"], expected["walks"])
                    self.assertEqual(sum(bool(w["path"]) for w in first["walks"]), 2 if two_pins else 1)

    def test_selected_same_stop_change_survives_a_slow_alternative(self):
        with self.corridor(change=True) as svc:
            q = request(origin=exact("P1", 1), destination=exact("T", 41),
                        allow_transfer=True, arrive_by=None)
            expected = svc.dispatch("recommend", q)["journeys"][0]
            self.assertEqual([leg["trip_id"] for leg in expected["legs"]], ["a", "c"])
            answer = self.delayed(svc, q)
            self.assertEqual(answer["coverage"]["same_stop_transfer_searches"], 1)
            self.assertEqual(answer["recommended_index"], 0)
            first = answer["journeys"][0]
            self.assertEqual([leg["trip_id"] for leg in first["legs"]], ["a", "c"])
            self.assertEqual(first["transfer"], expected["transfer"])
            self.assertEqual(first["transfer"]["actual_minimum_wait_seconds"], 300)

    def test_a_missed_boarding_cannot_be_saved_by_skipping_access(self):
        with self.corridor(missed=True) as svc:
            q = request(origin=f.point(0, 0), destination=exact("T", 41), allow_transfer=False, arrive_by=None)
            available = svc.dispatch("recommend", q)["journeys"]
            self.assertEqual([j["legs"][0]["trip_id"] for j in available], ["b"])
            answer = self.delayed(svc, q)
            self.assertIsNone(answer["recommended_index"])
            self.assertEqual(answer["journeys"], [])

    def test_resuming_alternatives_never_rechecks_a_pair(self):
        for change in (False, True):
            with self.subTest(change=change), self.corridor(change=change) as svc, \
                    patch.object(routing, "plan_journeys", wraps=routing.plan_journeys) as scan:
                # Observe this pass alone. The separate walking-change solver
                # has its own pair limits and timetable calls.
                origin = exact("P1", 1) if change else f.point(0, 0)
                with closing(svc._index("bus")) as db:
                    answer = multimodal.plan_multimodal(
                        db, None, walking.WalkingGraph(svc.walk_dir), origin, exact("T", 41), f.NOW,
                        automatic=True, bus_transfers=int(change))
                calls = [(call.args[1], call.args[2], call.kwargs["max_transfers"])
                         for call in scan.call_args_list]
                self.assertEqual(len(calls), len(set(calls)))
                self.assertEqual(len(calls), answer["coverage"]["direct_schedule_checks"])
                self.assertIn(("P1", "T", int(change)), calls)
                self.assertIn(("P2", "T", 0), calls)
                self.assertEqual({j["legs"][0]["trip_id"] for j in answer["journeys"]}, {"a", "b"})

    def test_cancellation_before_second_endpoint_prevents_service_scan(self):
        with self.corridor() as svc:
            q = request(origin=f.point(0, 0), destination=exact("T", 41),
                        allow_transfer=False, arrive_by=None)
            original = point_bus_auto._shortlist
            cancelled = False

            def interrupt(conn, point, direction, *args, **kw):
                nonlocal cancelled
                ids = original(conn, point, direction, *args, **kw)
                if direction == "egress":
                    cancelled = True
                    # Advance past the throttled client disconnect poll.
                    clock.monotonic.return_value += .1
                return ids

            with patch.object(search_limits, "time") as clock, search_limits.cancel_when(lambda: cancelled), \
                    patch.object(point_bus_auto, "_shortlist", interrupt), \
                    patch.object(routing, "plan_journeys", side_effect=AssertionError) as scan:
                clock.monotonic.return_value = 100.
                answer = svc.dispatch("recommend", q)
            self.assertIn("request_cancelled", answer["coverage"]["truncation_reasons"])
            self.assertEqual(answer["journeys"], [])
            scan.assert_not_called()
            self.assertEqual(svc.dispatch("recommend", q)["journeys"][0]["legs"][0]["trip_id"], "a")

    def test_interleaving_walks_preserves_each_side_limit(self):
        with fixture(bus=False, walking=False) as (svc, _), \
                patch.object(multimodal, "MAX_AUTOMATIC_WALKS_PER_SIDE", 1):
            stops = [(f"S{i}", i) for i in (1, 2, 3, 51, 52, 53)]
            trips = [(str(i), f"S{i}", f"S{54-i}", "08:20:00", "08:50:00") for i in (1, 2, 3)]
            add_feed(svc, "bus", stops, trips)
            left, right = list(range(4)), list(range(51, 55))
            f.create_walk_graph(svc.walk_dir, [f.node(i, i, 0) for i in left + right],
                                [f.way(left), f.way(right)])
            answer = svc.dispatch("recommend", request(origin=f.point(0, 0), destination=f.point(54, 0),
                                                       allow_transfer=False, arrive_by=None))
            cov = answer["coverage"]
            self.assertEqual(cov["max_walks_per_mode_per_side"], 2)
            for side in ("access", "egress"):
                self.assertEqual(cov[f"candidate_{side}_counts"]["bus"], 2)
                self.assertIn(side + "_walk_cap", cov["truncation_reasons"])
            self.assertEqual({j["legs"][0]["trip_id"] for j in answer["journeys"]}, {"1", "2"})


class ColdCatalogTests(unittest.TestCase):
    def test_shipped_catalog_matches_full_decode_including_area_anchors(self):
        from scripts.audit_release import BASEMAP, PINNED
        self.assertEqual(places._BUNDLED_DIGEST, PINNED[BASEMAP + "hyderabad.geojson"])
        raw = places.DATA_PATH.read_bytes()

        def extract(features):
            return [p for f in features if (p := places._feature_place(f)) is not None]

        # Force the general decoder for the same bytes and compare all
        # supported features before sorting or deduplication.
        with patch.object(places, "_BUNDLED_DIGEST", ""):
            expected = extract(places._place_features(raw))
        with patch.object(places.json, "loads", side_effect=AssertionError):
            self.assertEqual(extract(places._place_features(raw)), expected)
        self.assertTrue(any(p.coordinate_basis == "representative_point" for p in expected))

    def test_partial_or_replaced_map_cannot_use_the_compact_layout(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "new.geojson"
            path.write_text('{"features":[{"geometry":{"type":"Point","coordinates":[78.4,17.4]},'
                            '"properties":{"class":"town","name":"Town","kind":"place"},'
                            '"type":"Feature"}],"type":"FeatureCollection"}', encoding="utf-8")
            self.assertEqual(places._read_catalog(path, (1, 1))[0].name, "Town")
            path.write_bytes(path.read_bytes()[:-2])
            with self.assertRaises(places.PlaceDataUnavailable):
                places._read_catalog(path, (2, 2))


class IndependentEvidenceTests(unittest.TestCase):
    def test_original_calendar_and_overnight_approximate_occurrences(self):
        leg = dict(service_date="2026-12-25", route_id="bus", direction_id=0,
                   from_sequence=3, to_sequence=6, from_stop_id="a", to_stop_id="b",
                   departure="2026-12-26T00:30:00+05:30", arrival="2026-12-26T01:00:00+05:30",
                   timing_basis="schedule_approximate")
        trip = dict(route_id="bus", service_id="holiday", direction_id="0")
        seq = {3: dict(stop_id="a", departure_time="24:30:00", timepoint="0"),
               6: dict(stop_id="b", arrival_time="25:00:00", timepoint="1")}
        added = {("holiday", "20261225"): "1"}
        self.assertTrue(original.check_leg(leg, trip, seq, {}, added))
        for change in (dict(direction_id=1), dict(timing_basis="schedule"),
                       dict(arrival=leg["departure"]), dict(to_stop_id="a")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                original.check_leg(dict(leg, **change), trip, seq, {}, added)
        with self.assertRaises(ValueError):
            original.check_leg(leg, trip, {**seq, 3: dict(seq[3], pickup_type="1")}, {}, added)
        with self.assertRaises(ValueError):
            original.check_leg(leg, trip, seq, {}, {})
        service = {"holiday": dict(start_date="20261201", end_date="20261231", friday="1")}
        self.assertTrue(original.active(leg["service_date"], "holiday", service, {}))
        self.assertFalse(original.active(leg["service_date"], "holiday", service,
                                         {("holiday", "20261225"): "2"}))

    def test_differential_covers_permission_gap_and_departure_boundaries(self):
        trips = {"one": ("A", "X", 0, 300, False), "tight": ("X", "Z", 600, 800, False),
                 "early": ("X", "Z", 599, 780, False), "last": ("A", "Z", 86400, 87000, False),
                 "late": ("A", "Z", 86401, 87000, False), "closed": ("A", "Z", 0, 400, True)}
        expected = {("last",): (87000, 0)}
        self.assertEqual(differential.enumerate_options(trips, {"X": 300}, 0, False), expected)
        self.assertEqual(differential.enumerate_options(trips, {"X": None}, 0, True), expected)
        self.assertEqual(differential.enumerate_options(trips, {"X": 300}, 0, True),
                         {**expected, ("one", "tight"): (800, 1)})


class CommuteProtocolTests(unittest.TestCase):
    def test_departure_slots_and_negative_control_have_fixed_denominators(self):
        self.assertEqual(len(PLAN), 20)
        for n in range(4):
            self.assertEqual(sum(i == n for _, i, _ in PLAN), 5)
            self.assertEqual(sum(i == n for _, _, i in PLAN), 5)
        self.assertEqual(len(set(DATES)), 4)
        self.assertEqual(sum(k == "outside_access" for k, _, _ in PLAN), 1)
        self.assertTrue(all(0 <= a < b <= 24 for a, b in WINDOWS))

    def test_missing_coverage_is_unknown_and_hidden_nested_limits_are_partial(self):
        self.assertEqual(validation.bounds({}), ("unknown", False))
        self.assertEqual(validation.bounds({"search_truncated": 0}), ("unknown", False))
        self.assertEqual(validation.bounds({"search_truncated": False}), ("complete", False))
        for child in ({"search_truncated": True}, {"truncation_reasons": ["pair_cap"]}):
            self.assertEqual(validation.bounds({"search_truncated": False, "walking_changes": child}),
                             ("partial", True))
        self.assertEqual(validation.bounds({"search_truncated": True}), ("partial", False))

    def test_replayed_blocks_reject_an_edited_result_or_a_changed_source(self):
        with TemporaryDirectory() as tmp, patch.object(validation, "HOME", Path(tmp)):
            cases = [dict(id=str(i), split=b) for i, b in enumerate(validation.BLOCKS)]
            for i, block in enumerate(validation.BLOCKS):
                data = Path(tmp) / ("baseline-" + block + ".jsonl")
                data.write_text('{"id":"' + str(i) + '"}\n', encoding="utf-8")
                validation.write(data.with_suffix(".json"), dict(manifest="same", version="1.0.3",
                                 files={"planner": "one"}, results=digest(data)))
            load = lambda: validation.load_rows("baseline", "same", cases)
            self.assertEqual(len(load()), 2)
            with self.assertRaises(ValueError):
                validation.load_rows("baseline", "wrong", cases)
            meta = data.with_suffix(".json")
            previous = meta.read_bytes()
            meta.write_bytes(previous.replace(b'"one"', b'"changed"'))
            with self.assertRaises(ValueError):
                load()
            meta.write_bytes(previous)
            data.write_text('{"id":"0"}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load()

    def test_reference_rejects_wrong_walk_time_and_calendar(self):
        ref = CommuteReference.__new__(CommuteReference)
        ref.path = lambda *args: 120
        ref.active = lambda *args: False
        query = request(allow_transfer=False, arrive_by=None)
        case = dict(payload=query, kind="walk", witness={"walk": 120}, service_day="2026-12-25",
                    window=[7, 10], ceiling=120)
        self.assertEqual(ref.check_witness(case)["outcome"], "feasible")
        with self.assertRaisesRegex(ValueError, "reference walk"):
            ref.check_witness(dict(case, witness={"walk": 119}))
        with self.assertRaisesRegex(ValueError, "Inactive"):
            ref.check_witness(dict(case, witness={"legs": [["trip", 1, 2]]}))

    def test_path_statistics_never_count_a_disconnected_path_as_verified(self):
        bad = {"walks": [{"type": "osm_pedestrian_path", "kind": "direct", "path": []}]}
        self.assertEqual(validation.walk_checks(None, request(), bad), (1, 0))
        self.assertEqual(validation.walk_checks(None, request(), {"walks": [{"type": "exact_indexed_stop"}]}),
                         (0, 0))

    def test_denominators_include_empty_replies_and_the_slow_tail(self):
        rows = [dict(ms=i, state="partial", options=1, invalid=0, changes=0, checked_changes=0,
                     walks=0, verified_walks=0, timeout=False, hidden=False, correct_refusal=False,
                     within_witness=True, expected="feasible", success=True, disclosed=True,
                     deadline_ok=True, ranking=True, lookup=True, scope=True) for i in range(1, 21)]
        rows[0].update(expected="no_access", options=0, correct_refusal=True, success=False,
                       within_witness=False, state="complete")
        rows[-1].update(ms=90000, state="unknown", options=0, success=False, scope=False, within_witness=False)
        stats = validation.summarize(rows)
        self.assertEqual((stats["covered"], stats["supported"], stats["feasible"]), (18, 18, 19))
        self.assertEqual((stats["complete"], stats["partial"], stats["unknown"]), (1, 18, 1))
        self.assertEqual((stats["median_ms"], stats["p95_ms"]), (10.5, 19))
        self.assertEqual((stats["response_errors"], stats["correct_refusal"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
