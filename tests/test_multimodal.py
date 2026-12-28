"""Independent small GTFS + typed graph fixtures for bounded multimodal pilot."""
import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta

from transitsense import gtfs, map_geometry, routing
from transitsense.multimodal import plan_multimodal

P = {"lat": 17.4100, "lon": 78.4900, "name": "Origin"}
B0 = {"lat": 17.4103, "lon": 78.4900}
B1 = {"lat": 17.4200, "lon": 78.4900}
M0 = {"lat": 17.4204, "lon": 78.4900}
M1 = {"lat": 17.4300, "lon": 78.4900}
D = {"lat": 17.4303, "lon": 78.4900, "name": "Destination"}
FACILITY = {"bus_stop_id": "B1", "metro_stop_id": "M0",
            "facility": "Fixture facility", "source": "https://example.invalid/facility"}
EVIDENCE = {"source": "https://example.invalid/osm", "snapshot": "fixture",
            "sha256": "fixture-sha", "attribution": "OSM contributors",
            "license_url": "https://www.openstreetmap.org/copyright"}


def at(h, m=0):
    return datetime(2026, 12, 25, h, m, tzinfo=routing.IST)


def coords(p):
    return (p["lat"], p["lon"])


def fixture_db(mode, stops, first, second):
    conn = sqlite3.connect(":memory:")
    conn.executescript(gtfs.SCHEMA + gtfs.INDEXES)
    conn.executemany("INSERT INTO metadata VALUES (?,?)",
                     (("mode", mode), ("source", "synthetic fixture"), ("feed_version", "fixture")))
    for sid, p in stops:
        conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",
                     (sid, sid, p["lat"], p["lon"], None, 0))
    conn.execute("INSERT INTO routes VALUES (?,?,?)", (mode, mode, mode))
    conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)", (mode, mode, "S", "fixture", 0))
    conn.execute("INSERT INTO calendar VALUES (?,?,?,?,?,?,?,?,?,?)",
                 ("S", 1, 1, 1, 1, 1, 1, 1, "20261225", "20261225"))
    for i, (sid, t) in enumerate((first, second), 1):
        conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                     (mode, i, sid, t, t, 1, 0, 0))
    return conn


class FixtureGraph:
    available = True
    def __init__(self, omit_transfer=False, corrupt_transfer=False, large_snap=False):
        self.allowed = {
            (coords(P), coords(B0)): 60,
            (coords(B1), coords(M0)): 120,
            (coords(M1), coords(D)): 60,
        }
        self.omit_transfer = omit_transfer
        self.corrupt_transfer = corrupt_transfer
        self.large_snap = large_snap

    def route(self, origin, dest, max_distance_m, max_snap_m):
        key = (coords(origin), coords(dest))
        if key not in self.allowed:
            return None
        is_transfer = key == (coords(B1), coords(M0))
        if is_transfer and self.omit_transfer:
            return None
        path = [{"lat": p["lat"], "lon": p["lon"]} for p in (origin, dest)]
        if is_transfer and self.corrupt_transfer:
            path[0] = {"lat": 17.6, "lon": 78.6}
        distance = map_geometry.distance_m(*coords(origin), *coords(dest))
        return {"type": "osm_pedestrian_path", "distance_m": distance,
                "estimated_seconds": self.allowed[key], "path": path,
                "origin_snap_m": 16 if is_transfer and self.large_snap else 0, "destination_snap_m": 0,
                "evidence": EVIDENCE, "note": "fixture mapped walk"}


class MultimodalTests(unittest.TestCase):
    def setUp(self):
        self.bus = fixture_db("bus", [("B0", B0), ("B1", B1)],
                              ("B0", 8*3600+5*60), ("B1", 8*3600+15*60))
        self.metro = fixture_db("metro", [("M0", M0), ("M1", M1)],
                                ("M0", 8*3600+32*60), ("M1", 8*3600+45*60))
        self.addCleanup(self.bus.close)
        self.addCleanup(self.metro.close)

    def plan(self, graph=None, deadline=None, transfers=(FACILITY,)):
        return plan_multimodal(self.bus, self.metro, graph or FixtureGraph(),
                               P, D, at(8), deadline, transfers=transfers)

    def local_config(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        path = root / "interchanges.json"
        self.enterContext(patch("transitsense.multimodal.INTERCHANGE_FILE", path))
        example = Path(__file__).resolve().parents[1] / "interchanges.example.json"
        return path, json.loads(example.read_text(encoding="utf-8"))[0]

    def test_explicit_example_and_removal_disable_without_cache(self):
        path, pair = self.local_config()
        self.assertEqual(self.plan(transfers=None)["status"], "no_route")
        path.write_text(json.dumps([pair]))
        result = self.plan(transfers=None)
        self.assertEqual([j["mode"] for j in result["journeys"]], ["mixed"])
        self.assertNotIn("sha256", str(result["journeys"][0]["transfer"]))
        self.assertEqual(self.plan(FixtureGraph(omit_transfer=True), transfers=None)["status"], "no_route")
        path.unlink()
        self.assertEqual(self.plan(transfers=None)["status"], "no_route")

    def test_configuration_rejects_entire_file(self):
        path, pair = self.local_config()
        valid = json.dumps([pair])
        invalid = [b"\xff", b"{", b"{}", b"[]", b" " * 16384 + valid.encode(),
                   valid.replace("{", '{"facility":"Repeated",').encode(),
                   json.dumps([pair, pair]).encode(), json.dumps([pair, None]).encode(),
                   json.dumps([dict(pair, bus_stop_sha256=sha256(bytes([i])).hexdigest())
                               for i in range(9)]).encode()]
        for change in ({"bus_stop_sha256": "a"*63}, {"metro_stop_sha256": "G"*64},
                       {"facility": ""}, {"facility": "x\nY"}, {"facility": 1},
                       {"source": "https://ltmetro.com.evil.invalid/stations/x/"},
                       {"source": "javascript:bad"}, {"bus_stop_id": "B1"}):
            invalid.append(json.dumps([{**pair, **change}]).encode())
        for mode in ("bus", "metro"):
            mismatch = {**pair, mode + "_stop_sha256": sha256(b"unmatched").hexdigest()}
            invalid.append(json.dumps([pair, mismatch]).encode())
        for i, raw in enumerate(invalid):
            with self.subTest(case=i):
                path.write_bytes(raw)
                result = self.plan(transfers=None)
                self.assertEqual(result["status"], "no_route")
                self.assertFalse(result["coverage"]["interchanges_configured"])
                self.assertFalse(result["coverage"]["supported_transfer_directions"])

    def test_direct_modes_survive_disabled_interchanges(self):
        path, _ = self.local_config()
        graph = FixtureGraph()
        graph.allowed[(coords(P), coords(M0))] = 900
        graph.allowed[(coords(B1), coords(D))] = 900
        for data in (None, "broken"):
            if data:
                path.write_text(data)
            result = self.plan(graph, transfers=None)
            self.assertEqual({j["mode"] for j in result["journeys"]}, {"bus", "metro"})
            self.assertIn("disabled", result["notes"][-1])

    def test_bus_only_never_reads_local_configuration(self):
        with patch("transitsense.multimodal._load_interchanges", side_effect=AssertionError):
            plan_multimodal(self.bus, None, FixtureGraph(), P, D, at(8), bus_only=True)

    def test_exact_mixed_path_with_transfer_allowances(self):
        result = self.plan(deadline=at(9))
        self.assertEqual(result["status"], "ok")
        j = result["journeys"][0]
        self.assertEqual(j["mode"], "mixed")
        self.assertEqual([(l["mode"], l["from_stop_id"], l["to_stop_id"]) for l in j["legs"]],
                         [("bus", "B0", "B1"), ("metro", "M0", "M1")])
        self.assertEqual([w["kind"] for w in j["walks"]], ["access", "transfer", "egress"])
        self.assertEqual(j["walks"][1]["station_access_allowance_seconds"], 480)
        self.assertEqual(j["transfer"]["buffer_seconds"], 300)
        self.assertEqual(j["arrival"], at(8, 54).isoformat())
        self.assertEqual(j["scheduled_deadline_status"], "schedule_suggests_within_deadline")
        self.assertEqual(j["total_station_access_allowance_seconds"], 960)

    def test_reverse_metro_bus_uses_exit_allowance_at_transfer(self):
        bus = fixture_db("bus", [("B0", B0), ("B1", B1)],
                         ("B1", 8*3600+36*60), ("B0", 8*3600+46*60))
        metro = fixture_db("metro", [("M0", M0), ("M1", M1)],
                           ("M1", 8*3600+10*60), ("M0", 8*3600+20*60))
        self.addCleanup(bus.close)
        self.addCleanup(metro.close)
        graph = FixtureGraph()
        graph.allowed = {(coords(D), coords(M1)): 60,
                         (coords(M0), coords(B1)): 120,
                         (coords(B0), coords(P)): 60}
        result = plan_multimodal(bus, metro, graph, D, P, at(8), transfers=[FACILITY])
        self.assertEqual(result["status"], "ok")
        j = result["journeys"][0]
        self.assertEqual([leg["mode"] for leg in j["legs"]], ["metro", "bus"])
        self.assertEqual(j["walks"][0]["station_access_kind"], "entry")
        self.assertEqual(j["walks"][1]["station_access_kind"], "exit")
        self.assertEqual(j["walks"][2]["station_access_allowance_seconds"], 0)
        self.assertEqual(j["arrival"], at(8, 47).isoformat())

    def test_transfer_timing_impossible_with_allowance(self):
        self.metro.execute("UPDATE stop_times SET departure=?,arrival=? WHERE stop_id='M0'",
                           (8*3600+29*60, 8*3600+29*60))
        self.assertEqual(self.plan()["status"], "no_route")

    def test_graph_route_missing_or_malformed(self):
        for graph in (FixtureGraph(omit_transfer=True), FixtureGraph(corrupt_transfer=True), FixtureGraph(large_snap=True)):
            self.assertEqual(self.plan(graph)["status"], "no_route")

    def test_compare_one_best_of_each_mode(self):
        graph = FixtureGraph()
        graph.allowed[(coords(P), coords(M0))] = 900
        graph.allowed[(coords(B1), coords(D))] = 900
        result = self.plan(graph)
        self.assertEqual({j["mode"] for j in result["journeys"]}, {"bus", "metro", "mixed"})
        self.assertEqual(result["journeys"][0]["mode"], "bus")
        metro = next(j for j in result["journeys"] if j["mode"] == "metro")
        self.assertEqual(metro["total_station_access_allowance_seconds"], 960)
        self.assertEqual(len(metro["legs"]), 1)

    def test_budget_preserves_supported_partial_result(self):
        graph = FixtureGraph()
        graph.allowed[(coords(P), coords(M0))] = 900
        graph.allowed[(coords(B1), coords(D))] = 900
        with patch("transitsense.multimodal.MAX_DIRECT_CHECKS", 1):
            result = self.plan(graph)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["journeys"][0]["mode"], "bus")
        self.assertTrue(result["coverage"]["search_truncated"])
        self.assertEqual(result["coverage"]["truncation_reason"], "direct_schedule_call_budget")
        self.assertEqual(result["coverage"]["direct_schedule_checks"], 1)
        with patch("transitsense.multimodal.SEARCH_BUDGET_SECONDS", 0):
            result = self.plan(graph)
        self.assertEqual(result["status"], "no_route")
        self.assertTrue(result["coverage"]["search_truncated"])
        self.assertIn("other routes may exist", result["reason"])

    def test_unverified_facility_not_in_catalogue(self):
        self.assertEqual(self.plan(transfers=())["status"], "no_route")

    def test_deadline_miss_is_not_feasible_claim(self):
        j = self.plan(deadline=at(8, 50))["journeys"][0]
        self.assertEqual(j["scheduled_deadline_status"], "schedule_suggests_after_deadline")
        self.assertGreater(datetime.fromisoformat(j["arrival_window"][-1]), at(8, 50))

    def test_missing_graph_or_invalid_location_rejected(self):
        self.assertEqual(plan_multimodal(self.bus, self.metro, None, P, D, at(8))["status"], "unsupported")
        self.assertEqual(plan_multimodal(self.bus, self.metro, FixtureGraph(),
                         {"lat": 0, "lon": 0}, D, at(8))["status"], "invalid_request")


    def test_explicit_bus_only_skips_metro_and_transfers(self):
        from transitsense.point_decisions import assess_point
        graph=FixtureGraph();graph.allowed[(coords(B1),coords(D))]=900
        class PoisonMetro:
            def execute(self,*args):raise AssertionError('Bus-only must not touch metro')
        result=plan_multimodal(self.bus,PoisonMetro(),graph,P,D,at(8),at(9),transfers=[FACILITY],bus_only=True)
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(set(result['evidence']),{'bus'})
        self.assertEqual(result['coverage']['network_scope'],'bus_only')
        self.assertEqual(result['coverage']['candidate_access_counts']['metro'],0)
        self.assertEqual(result['coverage']['candidate_egress_counts']['metro'],0)
        self.assertEqual(result['coverage']['supported_transfer_directions'],[])
        self.assertEqual(result['coverage']['max_access_snap_m'],30)
        j=result['journeys'][0]
        self.assertEqual(j['mode'],'bus')
        self.assertEqual([leg['mode'] for leg in j['legs']],['bus'])
        self.assertEqual([w['kind'] for w in j['walks']],['access','egress'])
        self.assertEqual(j['arrival'],at(8,30).isoformat())
        self.assertEqual(j['total_station_access_allowance_seconds'],0)
        self.assertEqual(set(j['evidence']),{'bus'})
        self.assertEqual(assess_point(result,[],arrive_by=at(9).isoformat(),checked_at=int(at(8).timestamp()),live_requested=False)['recommended_index'],0)
        self.assertEqual(plan_multimodal(self.bus,None,graph,P,D,at(8),bus_only=True)['status'],'ok')
        self.assertEqual(plan_multimodal(self.bus,None,graph,P,D,at(8))['status'],'unsupported')
        self.assertEqual(plan_multimodal(self.bus,None,graph,P,D,at(8),bus_only=1)['status'],'invalid_request')

    def test_bus_only_does_not_relax_snap_or_deadline(self):
        from transitsense.point_decisions import assess_point
        class OversnapGraph(FixtureGraph):
            def route(self,origin,dest,max_distance_m,max_snap_m):
                res=super().route(origin,dest,max_distance_m,max_snap_m)
                if res and coords(origin)==coords(P):res['origin_snap_m']=31
                return res
        graph=OversnapGraph();graph.allowed[(coords(B1),coords(D))]=900
        result=plan_multimodal(self.bus,None,graph,P,D,at(8),bus_only=True)
        self.assertEqual(result['status'],'no_route')
        self.assertEqual(result['coverage']['candidate_access_counts']['bus'],0)
        normal=FixtureGraph();normal.allowed[(coords(B1),coords(D))]=900
        result=plan_multimodal(self.bus,None,normal,P,D,at(8),at(8,29),bus_only=True)
        d=assess_point(result,[],arrive_by=at(8,29).isoformat(),checked_at=int(at(8).timestamp()),live_requested=False)
        self.assertIsNone(d['recommended_index']);self.assertEqual(d['state'],'deadline_estimated_missed')

    def add_bus_transfer_fixture(self, cross=False):
        b2={"lat":M1["lat"],"lon":M1["lon"]}
        self.bus.execute("INSERT OR REPLACE INTO metadata VALUES (?,?)",('sha256','a'*64))
        self.bus.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",('B2','B2',b2['lat'],b2['lon'],None,0))
        change='B1'
        if cross:
            change='BX';self.bus.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",('BX','BX',B1['lat'],B1['lon'],None,0))
            self.bus.execute("INSERT INTO transfers VALUES ('B1','BX',2,300)")
        self.bus.execute("INSERT INTO routes VALUES (?,?,?)",('bus2','bus2','bus2'))
        self.bus.execute("INSERT INTO trips VALUES (?,?,?,?,?)",('second','bus2','S','fixture',0))
        for i,(sid,t) in enumerate(((change,8*3600+20*60),('B2',8*3600+40*60)),1):
            self.bus.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",('second',i,sid,t,t,1,0,0))
        class HashGraph(FixtureGraph):
            def route(self,*args,**kwargs):
                res=super().route(*args,**kwargs)
                if res:res['evidence']={**res['evidence'],'sha256':'b'*64}
                return res
        graph=HashGraph();graph.allowed[(coords(b2),coords(D))]=60
        return graph

    def test_one_same_stop_bus_transfer_is_explicit_opt_in(self):
        from transitsense.point_decisions import assess_point
        g=self.add_bus_transfer_fixture()
        self.assertEqual(plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True)['status'],'no_route')
        r=plan_multimodal(self.bus,None,g,P,D,at(8),at(9),bus_only=True,bus_transfers=1)
        self.assertEqual(r['status'],'ok',r)
        self.assertEqual(r['bus_transfers'],1);self.assertEqual(r['coverage']['max_bus_transfers'],1)
        j=r['journeys'][0]
        self.assertEqual(j['mode'],'bus');self.assertEqual(j['transfers'],1)
        self.assertEqual([l['trip_id'] for l in j['legs']],['bus','second'])
        self.assertEqual([w['kind'] for w in j['walks']],['access','egress'])
        self.assertEqual(j['arrival'],at(8,41).isoformat())
        t=j['transfer'];self.assertEqual(t['kind'],'same_stop_wait')
        self.assertEqual(t['from_stop_id'],t['to_stop_id']);self.assertEqual(t['buffer_seconds'],300)
        self.assertEqual(t['actual_minimum_wait_seconds'],300)
        self.assertEqual(t['departure'],at(8,15).isoformat());self.assertEqual(t['arrival'],at(8,20).isoformat())
        self.assertEqual(j['total_station_access_allowance_seconds'],0)
        self.assertEqual(assess_point(r,[],arrive_by=at(9).isoformat(),checked_at=int(at(8).timestamp()),live_requested=False)['recommended_index'],0)
        self.assertEqual(plan_multimodal(self.bus,self.metro,g,P,D,at(8),bus_transfers=1)['status'],'invalid_request')

    def test_same_stop_transfer_floor_forbidden_and_pickup(self):
        g=self.add_bus_transfer_fixture()
        self.bus.execute("INSERT INTO transfers VALUES ('B1','B1',2,60)")
        self.bus.execute("INSERT INTO trips VALUES (?,?,?,?,?)",('tooSoon','bus2','S','fixture',0))
        for i,(sid,t) in enumerate((('B1',8*3600+17*60),('B2',8*3600+30*60)),1):
            self.bus.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",('tooSoon',i,sid,t,t,1,0,0))
        r=plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True,bus_transfers=1)
        self.assertTrue(r['journeys'],r);self.assertTrue(all(j['legs'][1]['trip_id']=='second' for j in r['journeys']))
        self.bus.execute("UPDATE transfers SET transfer_type=3,min_transfer_time=NULL")
        self.assertEqual(plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True,bus_transfers=1)['status'],'no_route')
        self.bus.execute("DELETE FROM transfers")
        self.bus.execute("UPDATE stop_times SET pickup_type=1 WHERE stop_id='B1' AND trip_id IN ('second','tooSoon')")
        self.assertEqual(plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True,bus_transfers=1)['status'],'no_route')

    def test_cross_stop_explicit_link_not_used_in_point_pilot(self):
        g=self.add_bus_transfer_fixture(cross=True)
        self.assertEqual(routing.plan_journeys(self.bus,'B0','B2',at(8),max_transfers=1)['status'],'ok')
        r=plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True,bus_transfers=1)
        self.assertEqual(r['status'],'no_route',r)

    def test_same_stop_transfer_scan_partial_retains_direct(self):
        g=self.add_bus_transfer_fixture()
        self.bus.execute("INSERT INTO trips VALUES (?,?,?,?,?)",('direct','bus2','S','fixture',0))
        for i,(sid,t) in enumerate((('B0',8*3600+5*60),('B2',8*3600+55*60)),1):
            self.bus.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",('direct',i,sid,t,t,1,0,0))
        with patch('transitsense.routing.POINT_SAME_STOP_SCAN_CHECKS',0):
            r=plan_multimodal(self.bus,None,g,P,D,at(8),bus_only=True,bus_transfers=1)
        self.assertEqual(r['status'],'ok',r);self.assertTrue(r['coverage']['search_truncated'])
        self.assertTrue(all(j['transfers']==0 for j in r['journeys']))
        self.assertEqual(r['coverage']['truncation_reason'],'same_stop_transfer_scan_budget')

if __name__ == "__main__":
    unittest.main()
