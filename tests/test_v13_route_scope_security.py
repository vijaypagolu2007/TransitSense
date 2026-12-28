"""Independent console seam: selected-route-only positions, no implicit network."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import json

from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA
from transitsense import map_snapshot as m
from test_map_snapshot import NOW, VERSION, body, pos


class RouteScopeSecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        with closing(sqlite3.connect(self.root / "bus.sqlite3")) as conn:
            conn.executescript(SCHEMA)
            conn.executemany("INSERT INTO metadata VALUES (?,?)", [("mode","bus"),("feed_version",VERSION)])
            conn.executemany("INSERT INTO routes VALUES (?,?,?)", [("R","Route R","Selected route"),("S","Route S","Unrelated")])
            conn.commit()
        self.svc = ConsoleService(self.root,self.root/"memory.sqlite3",clock=lambda:NOW)

    def test_rejected_empty_unknown_routes_never_reach_provider_fetch_even_with_cache(self):
        with patch.object(self.svc, "_fetch", side_effect=AssertionError("unauthorized fetch")) as fetch:
            for extra in ({}, {"route_ids":[]}, {"route_ids":["missing"]}, {"route_ids":["R","missing"]},
                          {"route_ids":["R"],"live":False}, {"route_ids":"R"}, {"route_ids":["R"]*11}):
                result=self.svc.dispatch("map-snapshot",{"mode":"bus","live":True,**extra})
                self.assertEqual(result["status"],"invalid_request",result)
            metro=self.svc.dispatch("map-snapshot",{"mode":"metro","live":True,"route_ids":["R"]})
            self.assertEqual(metro["status"],"not_supported")
            self.assertEqual(metro["observations"],[])
            fetch.assert_not_called()
        self.assertFalse(self.svc.memory_db.exists())

    def test_unrelated_and_unknown_coordinates_never_cross_console(self):
        selected=pos("selected","R",lat=17.401,lon=78.501)
        unrelated=pos("unrelated","S",lat=17.402,lon=78.502)
        unknown=pos("unknown","MISSING",lat=17.403,lon=78.503)
        sources={m.BUS_STATUS:{"ok":True,"feed_time":NOW-5},
                 m.POSITIONS:body([selected,unrelated,unknown])}
        with patch.object(self.svc,"_fetch",side_effect=lambda url:sources[url]) as fetch:
            result=self.svc.dispatch("map-snapshot",{"mode":"bus","live":True,"route_ids":["R"]})
            self.assertEqual(result["status"],"fresh_observations")
            self.assertEqual(result["observed_count"],3)
            self.assertEqual(result["matched_route_count"],1)
            self.assertEqual(result["other_indexed_route_count"],1)
            self.assertEqual(result["unknown_route_count"],1)
            self.assertEqual(result["displayed_count"],1)
            self.assertEqual(set(result["route_catalog"]),{"R"})
            self.assertEqual([(p["route_id"],p["lat"],p["lon"]) for p in result["observations"]],
                             [("R",17.401,78.501)])
            self.assertEqual(fetch.call_count,2)
        serialized=json.dumps(result)
        for private in ("PRIVATE-","MISSING","17.402","78.502","17.403","78.503","Unrelated"):
            self.assertNotIn(private,serialized)
        self.assertFalse(self.svc.memory_db.exists())

    def test_mismatched_feed_cannot_reveal_any_coordinates(self):
        sources={m.BUS_STATUS:{"ok":True,"feed_time":NOW-5},
                 m.POSITIONS:body([pos("selected","R",lat=17.401,lon=78.501)],version="different")}
        with patch.object(self.svc,"_fetch",side_effect=lambda url:sources[url]):
            result=self.svc.dispatch("map-snapshot",{"mode":"bus","live":True,"route_ids":["R"]})
        self.assertEqual(result["status"],"fresh_observations")
        self.assertFalse(result["static_version_match"])
        self.assertEqual(result["observations"],[])
        self.assertEqual(result["route_catalog"],{})
        self.assertIn("service remains unknown",result["reason"])
