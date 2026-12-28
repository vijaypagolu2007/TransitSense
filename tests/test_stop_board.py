"""Exact-stop schedule fixture checks, no live calls."""
from datetime import datetime
import json
import sqlite3
import unittest

from test_routing import SCHEMA, when, sec
from transitsense.stop_board import departures


class StopBoardTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)", [("mode","bus"),("feed_version","fixture-v1")])
        self.conn.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)", [
            ("A","Main stop",17.4,78.5,None,0), ("B","Same name",17.41,78.5,None,0),
            ("C","Terminus",17.42,78.5,None,0), ("D","Main stop",17.43,78.5,None,0),
            ("hub","Parent station",17.4,78.5,None,1)])
        self.service("S")
    def service(self, service, start="20261225", end="20261225", days=(1,1,1,1,1,1,1)):
        self.conn.execute("INSERT INTO calendar VALUES (?,?,?,?,?,?,?,?,?,?)",(service,*days,start,end))
    def trip(self, tid, points, *, route="private-route-id", number="280", headsign="Towards city", service="S"):
        self.conn.execute("INSERT OR IGNORE INTO routes VALUES (?,?,?)",(route,number,"Published route"))
        self.conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(tid,route,service,headsign,0))
        for n,p in enumerate(points,1):
            if len(p)==2: stop,stamp=p; a=d=stamp; tp=1; pickup=dropoff=0
            else: stop,a,d,tp,pickup,dropoff=p
            self.conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",(tid,n,stop,a,d,tp,pickup,dropoff))
    def board(self, at=None, stop="A", **kwargs):
        return departures(self.conn,stop,at or when(),**kwargs)
    def test_order_and_limit_and_no_private_ids(self):
        for i in range(14):
            self.trip("private-trip-"+str(i), [("A",sec(8,i)),("C",sec(9))])
        self.trip("previous", [("A",sec(7,59)),("C",sec(8,20))])
        self.trip("future", [("A",sec(9,1)),("C",sec(10))])
        self.trip("wrong-stop", [("D",sec(8,1)),("C",sec(8,20))], route="wrong-route",number="999")
        r=self.board()
        self.assertEqual(r["status"],"ok")
        self.assertEqual(len(r["departures"]),12)
        self.assertTrue(r["limited"])
        self.assertEqual([datetime.fromisoformat(x["departure"]).minute for x in r["departures"]],list(range(12)))
        self.assertEqual({x["route_number"] for x in r["departures"]},{"280"})
        self.assertEqual(r["live_status"],"not_evaluated")
        self.assertNotIn("private-trip",json.dumps(r));self.assertNotIn("private-route-id",json.dumps(r))
    def test_pickup_and_terminus_and_wrong_chronology(self):
        for pickup in (1,2,3):
            self.trip("prohibited"+str(pickup),[("A",sec(8,1),sec(8,1),1,pickup,0),("C",sec(8,30))])
        self.trip("terminus",[("B",sec(8)),("A",sec(8,10))])
        self.trip("no-downstream-dropoff",[("A",sec(8,1)),("C",sec(8,30),sec(8,30),1,0,1)])
        self.trip("backwards",[("A",sec(8,5)),("C",sec(8,4))])
        self.assertEqual(self.board()["status"],"no_departures")
    def test_headsign_fallback_approximate_and_loop(self):
        self.trip("loop",[("A",sec(8)),("B",sec(8,5)),("A",sec(8,10),sec(8,10),0,0,0),("C",sec(8,40))],headsign="")
        r=self.board(when(8,6))
        self.assertEqual(len(r["departures"]),1)
        self.assertEqual(r["departures"][0]["timing_basis"],"schedule_approximate")
        self.assertEqual(r["departures"][0]["destination"],"Terminus")
        self.assertEqual(r["departures"][0]["destination_basis"],"last_downstream_alightable_stop")
    def test_calendar_exceptions_and_previous_service_date(self):
        self.service("inactive",start="20261225",end="20261226",days=(0,0,0,0,0,0,0))
        self.conn.execute("INSERT INTO calendar_dates VALUES (?,?,?)",("inactive","20261226",1))
        self.conn.execute("INSERT INTO calendar_dates VALUES (?,?,?)",("S","20261226",2))
        self.trip("overnight",[("A",sec(24,15)),("C",sec(25))],number="280")
        self.trip("exception",[("A",sec(0,20)),("C",sec(1))],route="private-route-2",number="3",service="inactive")
        self.trip("no-service",[("A",sec(0,10)),("C",sec(1))],route="private-route-3",number="4")
        r=self.board(when(0,0,26))
        self.assertEqual([x["route_number"] for x in r["departures"]],["280","3"])
        self.assertEqual([datetime.fromisoformat(x["departure"]).minute for x in r["departures"]],[15,20])
    def test_multi_day_service_offset(self):
        self.trip("late-service",[("A",sec(48,30)),("C",sec(49))])
        r=self.board(when(0,0,27))
        self.assertEqual(len(r["departures"]),1)
        self.assertEqual(datetime.fromisoformat(r["departures"][0]["departure"]),when(0,30,27))
    def test_frequency_exact_and_estimated_headway(self):
        self.trip("exact",[("B",sec(7,50)),("A",sec(8)),("C",sec(8,30))])
        self.conn.execute("INSERT INTO frequencies VALUES(?,?,?,?,?)",("exact",sec(7,50),sec(8,20),600,1))
        self.trip("inexact",[("B",sec(7,50)),("A",sec(8)),("C",sec(8,30))],route="private-2",number="5")
        self.conn.execute("INSERT INTO frequencies VALUES(?,?,?,?,?)",("inexact",sec(7,50),sec(8,30),600,0))
        r=self.board(when(8,1))
        exact=[x for x in r["departures"] if x["timing_basis"]=="frequency_exact"]
        self.assertEqual([datetime.fromisoformat(x["departure"]).minute for x in exact],[10,20])
        estimate=[x for x in r["departures"] if x["timing_basis"]=="frequency_estimated"]
        self.assertEqual(len(estimate),1)
        self.assertIsNone(estimate[0]["departure"])
        self.assertEqual([datetime.fromisoformat(x).minute for x in estimate[0]["departure_window"]],[1,11])
    def test_invalid_stop_and_parent_no_expansion(self):
        for stop in ("unknown","hub"):
            self.assertEqual(self.board(stop=stop)["status"],"invalid_request")
        self.assertEqual(self.board(limit=13)["status"],"invalid_request")

    def test_pathological_stop_scan_budget_is_explicit(self):
        from unittest.mock import patch
        self.trip("one",[("A",sec(8)),("C",sec(8,30))])
        self.trip("two",[("A",sec(8,5)),("C",sec(8,40))])
        with patch("transitsense.stop_board.MAX_TRIPS",1):
            self.assertEqual(self.board()["status"],"unavailable")
        with patch("transitsense.stop_board.MAX_STOP_TIME_ROWS",2):
            board=self.board()
            self.assertEqual(board["status"],"unavailable")
            self.assertEqual(board["departures"],[])
            self.assertTrue(board["limited"])
