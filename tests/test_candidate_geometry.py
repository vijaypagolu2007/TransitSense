"""Synthetic schedule and geometry controls, independent of live sources."""
import sqlite3
import unittest
from datetime import timezone
from unittest.mock import patch

from test_routing import SCHEMA, sec, when
from transitsense import map_geometry, routing, stop_board


class CandidateRoutingTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA)
        self.db.execute("INSERT INTO metadata VALUES ('mode','bus')")
        self.db.execute("INSERT INTO routes VALUES ('R','42','Loop')")
        self.db.execute("INSERT INTO calendar_dates VALUES ('S','20261225',1)")
        self.db.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)", [
            ("hub","Station",17.4,78.5,None,1),
            ("A","Platform",17.4,78.5,"hub",0),
            ("B","Midway",17.41,78.51,None,0),
            ("C","End",17.42,78.52,None,0)])

    def trip(self, tid, ids, hour=8):
        self.db.execute("INSERT INTO trips VALUES (?,'R','S','Loop',0)", (tid,))
        self.db.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,1,0,0)", [
            (tid, i, sid, sec(hour, i), sec(hour, i)) for i, sid in enumerate(ids)])

    def test_only_ordered_direct_candidates_load_full_sequences(self):
        self.trip("loop", "CABC")
        self.trip("out", "AB")
        self.trip("in", "BC")
        self.trip("wrong-way", "CBA")
        with patch.object(routing, "_times_for", wraps=routing._times_for) as load:
            result = routing.plan_journeys(self.db, "hub", "C", when(), max_transfers=0)
        self.assertEqual(set(load.call_args.args[1]), {"loop"})
        leg = result["journeys"][0]["legs"][0]
        self.assertEqual((leg["from_sequence"], leg["to_sequence"]), (1, 3))
        self.assertEqual([p["stop_id"] for p in map_geometry.leg_geometry(self.db, leg)["points"]],
                         ["A", "B", "C"])

    def test_separate_trips_still_connect_when_transfers_enabled(self):
        self.trip("out", "AB")
        self.trip("in", "BC", 9)
        self.assertEqual(routing.plan_journeys(self.db, "A", "C", when(), 0)["status"], "no_route")
        result = routing.plan_journeys(self.db, "A", "C", when(), 1)
        self.assertEqual([leg["trip_id"] for leg in result["journeys"][0]["legs"]], ["out", "in"])

    def test_multiple_service_day_offsets_match_board_and_preserve_date(self):
        self.trip("late", "ABC", 48)
        instant = when(0, 0, 27).astimezone(timezone.utc)
        row = stop_board.departures(self.db, "A", instant)["departures"][0]
        result = routing.plan_journeys(self.db, "A", "C", instant, 0)
        self.assertEqual(result["status"], "ok")
        leg = result["journeys"][0]["legs"][0]
        self.assertEqual(leg["departure"], row["departure"])
        self.assertEqual(leg["service_date"], "2026-12-25")
        self.assertEqual(leg["arrival"], when(0, 2, 27).isoformat())
        self.db.execute("UPDATE calendar_dates SET exception_type=2")
        self.assertEqual(routing.plan_journeys(self.db, "A", "C", instant, 0)["status"], "no_route")

    def test_conflicting_direction_never_qualifies_for_shape(self):
        self.trip("out", "ABC")
        leg = routing.plan_journeys(self.db, "A", "C", when(), 0)["journeys"][0]["legs"][0]
        self.assertIsNotNone(map_geometry.leg_geometry(self.db, leg))
        for direction in (1, False, "0", 0.0, None):
            with self.subTest(direction=direction):
                self.assertIsNone(map_geometry.leg_geometry(self.db, {**leg, "direction_id": direction}))
