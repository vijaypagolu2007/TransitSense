"""Deterministic synthetic map identity controls, no provider or raw output."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import json
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from transitsense import map_snapshot,gtfs

NOW=1798225000
VERSION="fixture-v24"
CASES=(
 ("exact_route",{"routeId":"R"},"reported_route",None),
 ("exact_trip",{"tripId":"PRIVATE-trip"},"indexed_trip_route",None),
 ("exact_both",{"routeId":"R","tripId":"PRIVATE-trip","directionId":0},"reported_route",None),
 ("extended_service_time",{"tripId":"PRIVATE-trip","startDate":"20280229","startTime":"25:00:00"},"indexed_trip_route",None),
 ("no_static_direction",{"tripId":"PRIVATE-trip-unknown-direction","directionId":1},"indexed_trip_route",None),
 ("reported_route_unindexed_trip",{"routeId":"R","tripId":"PRIVATE-outside"},"reported_route",None),
 ("malformed_date",{"routeId":"R","startDate":"20260230"},"unknown","malformed_descriptor"),
 ("malformed_time",{"tripId":"PRIVATE-trip","startTime":"14:60:00"},"unknown","malformed_descriptor"),
 ("malformed_direction",{"routeId":"R","directionId":True},"unknown","malformed_descriptor"),
 ("trip_direction_conflict",{"routeId":"R","tripId":"PRIVATE-trip","directionId":1},"unknown","direction_trip_conflict"),
 ("route_trip_conflict",{"routeId":"S","tripId":"PRIVATE-trip"},"unknown","route_trip_conflict"),
 ("missing_descriptor",None,"unknown","missing_route_and_trip"),
 ("unindexed_trip",{"tripId":"PRIVATE-outside"},"unknown","trip_not_indexed"),
 ("unindexed_route",{"routeId":"PRIVATE-outside"},"unknown","route_not_indexed"),
 ("non_scheduled",{"routeId":"R","scheduleRelationship":"CANCELED"},"unknown","non_scheduled_relationship"),
 ("version_mismatch",{"routeId":"R"},"unknown","index_scope_unavailable"),
 ("ambiguous_route",{"tripId":"PRIVATE-trip"},"unknown","indexed_trip_invalid_or_ambiguous"),
 ("bad_static_direction",{"tripId":"PRIVATE-trip"},"unknown","indexed_trip_invalid_or_ambiguous"),
 ("lookup_unavailable",{"tripId":"PRIVATE-trip"},"unknown","trip_lookup_unavailable"),
)


def fixture():
    c=sqlite3.connect(":memory:")
    c.executescript(gtfs.SCHEMA)
    c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version",VERSION)])
    c.executemany("INSERT INTO routes VALUES (?,?,?)",[("R","1","First public route"),("S","2","Second public route")])
    c.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[("PRIVATE-trip","R","svc","",0),
          ("PRIVATE-trip-unknown-direction","R","svc","",None)])
    return c


def run():
    reports=[];external=[]
    def deny(*args,**kwargs):
        external.append(True);raise AssertionError("No external request allowed")
    with patch("socket.socket.connect",side_effect=deny),patch("transitsense.live.get_json",side_effect=deny):
        for label,descriptor,basis,blocker in CASES:
            with closing(fixture()) as conn:
                version=VERSION
                if label=="version_mismatch":version="fixture-other"
                elif label=="ambiguous_route":
                    conn.execute("DROP TABLE routes")
                    conn.execute("CREATE TABLE routes(route_id,short_name,long_name)")
                    conn.executemany("INSERT INTO routes VALUES (?,?,?)",[("R","1","Same"),("R","1","Same")])
                elif label=="bad_static_direction":
                    conn.execute("UPDATE trips SET direction_id=7 WHERE trip_id='PRIVATE-trip'")
                elif label=="lookup_unavailable":conn.execute("DROP TABLE trips")
                entity={"id":"PRIVATE-entity","vehicle":{"vehicle":{"id":"PRIVATE-vehicle"},
                        "timestamp":NOW-5,"position":{"latitude":17.4412345,"longitude":78.4412345}}}
                if descriptor is not None:entity["vehicle"]["trip"]=deepcopy(descriptor)
                rows=[entity];before=deepcopy(rows);calls=[]
                status={"ok":True,"feed_time":NOW-5}
                positions={"header":{"timestamp":NOW-5,"feedVersion":version},"entity":rows}
                def fetch(url):
                    calls.append(url)
                    return {map_snapshot.BUS_STATUS:status,map_snapshot.POSITIONS:positions}[url]
                out=map_snapshot.snapshot(fetch,NOW,conn,["R"])
                assert rows==before and calls==[map_snapshot.BUS_STATUS,map_snapshot.POSITIONS]
                assert out["status"]=="fresh_observations" and out["observed_count"]==1
                assert out["route_identity_counts"][basis]==1
                reasons=out["route_identity_diagnostics"]["unknown_reason_counts"]
                expected={blocker:1} if blocker else {}
                assert {k:v for k,v in reasons.items() if v}==expected
                assert sum(reasons.values())==out["unknown_route_count"]
                assert (out["observations"][0].get("route_id")=="R")== (basis!="unknown")
                assert "PRIVATE-" not in json.dumps(out)
                reports.append({"case":label,"route_basis":basis,"unknown_reason":blocker})
    assert not external
    encoded=json.dumps(reports)
    assert "PRIVATE-" not in encoded and "17.4412345" not in encoded and "78.4412345" not in encoded
    return {"label":"Controlled fictional route identity attribution; not service, dated trip or ETA evidence",
            "metrics":{"controlled_cases":len(reports),"mismatches":0,
                       "known_route_controls":sum(r["unknown_reason"] is None for r in reports),
                       "unknown_route_controls":sum(r["unknown_reason"] is not None for r in reports),
                       "external_provider_requests":0,"model_calls":0,"memory_writes":0},
            "cases":reports}

if __name__=="__main__":print(json.dumps(run(),sort_keys=True,indent=2))
