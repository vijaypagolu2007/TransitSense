"""Conservative route identity blockers. No live source/model or real records."""
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from transitsense import map_snapshot as m
from transitsense.gtfs import SCHEMA

NOW=1798225000
VERSION="fixture-v24"


def index():
    conn=sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version",VERSION)])
    conn.executemany("INSERT INTO routes VALUES (?,?,?)",[("A","A","First public route"),("B","B","Second public route")])
    conn.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[
        ("PRIVATE-trip-a","A","svc","",0),("PRIVATE-trip-b","B","svc","",1),("PRIVATE-trip-unknown-dir","A","svc","",None)])
    return conn


def entity(i,trip=None):
    row={"id":"PRIVATE-entity-"+str(i),"vehicle":{"vehicle":{"id":"PRIVATE-vehicle-"+str(i)},
         "timestamp":NOW-5,"position":{"latitude":17.44123,"longitude":78.44123}}}
    if trip is not None:row["vehicle"]["trip"]=trip
    return row


def snapshot(conn,rows,version=VERSION,**kwargs):
    seen=[]
    status={"ok":True,"feed_time":NOW-5}
    payload={"header":{"timestamp":NOW-5,"feedVersion":version},"entity":rows}
    def fetch(url):
        seen.append(url)
        return status if url==m.BUS_STATUS else payload
    before=deepcopy(rows)
    result=m.snapshot(fetch,NOW,conn,["A"],**kwargs)
    assert rows==before
    assert seen==[m.BUS_STATUS,m.POSITIONS]
    return result


class MapIdentityV24(unittest.TestCase):
    def setUp(self):
        self.conn=index();self.addCleanup(self.conn.close)

    def check(self,rows,expected,known=0,version=VERSION):
        result=snapshot(self.conn,rows,version)
        self.assertEqual(result["status"],"fresh_observations",result)
        self.assertEqual(result["route_identity_counts"]["unknown"],sum(expected.values()))
        actual={k:v for k,v in result["route_identity_diagnostics"]["unknown_reason_counts"].items() if v}
        self.assertEqual(actual,expected)
        self.assertEqual(result["observed_count"],sum(expected.values())+known)
        self.assertEqual(sum(result["route_identity_counts"].values()),result["observed_count"])
        self.assertEqual(result["matched_route_count"]+result["other_indexed_route_count"],known)
        self.assertNotIn("PRIVATE-",json.dumps(result))
        self.assertTrue(all(set(p)<= {"lat","lon","age_seconds","association","route_id"} for p in result["observations"]))
        return result

    def test_optional_absence_and_extended_service_time(self):
        rows=[
            entity(1,{"tripId":"PRIVATE-trip-a"}),
            entity(2,{"routeId":"A","startDate":None,"startTime":None,"directionId":None}),
            entity(3,{"tripId":"PRIVATE-trip-a","startDate":"20280229","startTime":"25:00:00","directionId":0}),
            entity(4,{"tripId":"PRIVATE-trip-unknown-dir","directionId":1}),
            entity(5,{"routeId":"A","tripId":"PRIVATE-outside","directionId":1}),
        ]
        result=self.check(rows,{},known=5)
        self.assertEqual(result["route_identity_counts"],{"reported_route":2,"indexed_trip_route":3,"unknown":0})

    def test_malformed_optional_descriptor_never_promotes(self):
        rows=[]
        base={"routeId":"A","tripId":"PRIVATE-trip-a"}
        for field,bads in (
            ("startDate",["",True,20261225,"20260230","2026122","2026-12-25","２０２６１２２５","20261225 "]),
            ("startTime",["",True,123,"12:60:00","12:30:60","-1:00:00","12:01","12:00:00 ","１２:００:００"]),
            ("directionId",[True,False,2,-1,"0",0.0]),
            ("routeId",[" A","A "]),("tripId",["PRIVATE-trip-a "," PRIVATE-trip-a"]),
        ):
            for bad in bads:rows.append(entity(len(rows),{**base,field:bad}))
        self.check(rows,{"malformed_descriptor":len(rows)})

    def test_direction_contradiction_and_route_trip_conflict(self):
        rows=[
            entity(0,{"tripId":"PRIVATE-trip-a","directionId":1}),
            entity(1,{"routeId":"A","tripId":"PRIVATE-trip-a","directionId":1}),
            entity(2,{"routeId":"B","tripId":"PRIVATE-trip-a","directionId":0}),
        ]
        self.check(rows,{"direction_trip_conflict":2,"route_trip_conflict":1})

    def test_unknown_reason_partition(self):
        rows=[entity(0),entity(1,{}),
              entity(2,{"tripId":"PRIVATE-outside"}),
              entity(3,{"routeId":"PRIVATE-outside"}),
              entity(4,{"routeId":"A","scheduleRelationship":"CANCELED"}),
              entity(5,{"routeId":"A","scheduleRelationship":True}),
              entity(6,{"routeId":[]}),
              entity(7,{"routeId":"A"})]
        self.check(rows,{"missing_route_and_trip":2,"trip_not_indexed":1,"route_not_indexed":1,
                         "non_scheduled_relationship":2,"malformed_descriptor":1},known=1)

    def test_version_gate_priority(self):
        self.check([entity(0),entity(1,{"routeId":"A","startDate":True}),entity(2,{"tripId":"PRIVATE-trip-a"})],
                   {"index_scope_unavailable":3},version="different")

    def test_ambiguous_static_trip_and_route_never_promote(self):
        self.conn.execute("DROP TABLE routes")
        self.conn.execute("CREATE TABLE routes(route_id,short_name,long_name)")
        self.conn.executemany("INSERT INTO routes VALUES (?,?,?)",[("A","1","X"),("A","1","X"),("B","2","Y")])
        # A duplicate route is invalid even when the names agree.
        self.check([entity(0,{"routeId":"A"}),entity(1,{"tripId":"PRIVATE-trip-a"}),
                    entity(2,{"routeId":"B","tripId":"PRIVATE-trip-b"})],
                   {"route_not_indexed":1,"indexed_trip_invalid_or_ambiguous":1},known=1)

    def test_corrupt_static_direction_and_missing_lookup(self):
        self.conn.execute("UPDATE trips SET direction_id=7 WHERE trip_id='PRIVATE-trip-a'")
        self.check([entity(0,{"routeId":"A","tripId":"PRIVATE-trip-a"}),entity(1,{"routeId":"A"})],
                   {"indexed_trip_invalid_or_ambiguous":1},known=1)
        self.conn.execute("DROP TABLE trips")
        self.check([entity(0,{"tripId":"PRIVATE-trip-a"}),entity(1,{"routeId":"A","tripId":"PRIVATE-trip-a"}),entity(2,{"routeId":"A"})],
                   {"trip_lookup_unavailable":2},known=1)

    def test_duplicate_metadata_fails_closed(self):
        self.conn.execute("DROP TABLE metadata")
        self.conn.execute("CREATE TABLE metadata(key,value)")
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)",
           [("mode","bus"),("feed_version",VERSION),("feed_version",VERSION)])
        self.check([entity(0,{"routeId":"A"})],{"index_scope_unavailable":1})

    def test_duplicate_conflicts_excluded_before_unknown_count(self):
        a=entity(1,{"tripId":"PRIVATE-trip-a","directionId":0})
        b=deepcopy(a);b["vehicle"]["trip"]["directionId"]=1
        self.check([a,b,entity(2)],{"missing_route_and_trip":1})

    def test_console_only_selected_coordinates_and_aggregate_blockers(self):
        from scripts.ui_fixture import fixture_service, EPOCH
        with fixture_service("indexed") as (svc,counters):
            rows=[entity(0,{"routeId":"R"}),entity(1,{"routeId":"R","startDate":"20260230"}),
                  entity(2,{"routeId":"S"}),entity(3)]
            for i,row in enumerate(rows):
                row["vehicle"]["timestamp"]=EPOCH-5
                row["vehicle"]["position"]["latitude"]=17.41+i*.01
            status={"ok":True,"feed_time":EPOCH-5}
            pos={"header":{"timestamp":EPOCH-5,"feedVersion":"ui-bus-v1"},"entity":rows}
            calls=[]
            def fetch(url):
                calls.append(url)
                return {m.BUS_STATUS:status,m.POSITIONS:pos}[url]
            with patch("transitsense.console.get_json",side_effect=fetch):
                out=svc.dispatch("map-snapshot",{"mode":"bus","live":True,"route_ids":["R"]})
            self.assertEqual(calls,[m.BUS_STATUS,m.POSITIONS])
            self.assertEqual(out["observed_count"],4)
            self.assertEqual(out["matched_route_count"],1)
            self.assertEqual(len(out["observations"]),1)
            self.assertEqual(out["observations"][0]["lat"],17.41)
            self.assertEqual(set(out["route_catalog"]),{"R"})
            self.assertEqual({k:v for k,v in out["route_identity_diagnostics"]["unknown_reason_counts"].items() if v},
                             {"missing_route_and_trip":1,"malformed_descriptor":1})
            self.assertNotIn("PRIVATE-",json.dumps(out))
            self.assertFalse(svc.memory_db.exists())

if __name__=="__main__":unittest.main()
