"""Independent explicit walking-to-stop API fixture. Fictional GTFS/OSM only."""
from contextlib import closing
from contextlib import contextmanager
from unittest.mock import patch
import json,sqlite3,unittest
import test_v11_walk_multimodal as v11
from test_v15_access_qa import verify_path
from test_v12_point_qa import NOW
from transitsense.console import ConsoleService
ORIGIN=v11.point(0,.1)
NO_PATH=v11.point(0,10)

@contextmanager
def board_walk_fixture(*,graph_available=True):
    f=v11.MixedTemporalQATests();f.setUp();f.bus.close()
    # The exact bus stop is deliberately 11m off the graph endpoint, and the
    # user pin is 11m off the graph start. Neither gap gets an inferred edge.
    with closing(sqlite3.connect(f.root/'bus.sqlite3')) as db, db:
        b=v11.point(1,.1)
        db.execute('UPDATE stops SET lat=?,lon=? WHERE stop_id=?',(b['lat'],b['lon'],'B0'))
        # Closer straight-line stop with no eligible pedestrian connection.
        x=v11.point(0,.6)
        db.execute('INSERT INTO stops VALUES(?,?,?,?,?,?)',('BAD','Disconnected stop',x['lat'],x['lon'],None,0))
        db.commit()
    calls=[]
    def deny(*a,**k):calls.append('forbidden');raise AssertionError('No provider/model authorized')
    svc=ConsoleService(f.root,f.root/'walk-board-memory.sqlite3',walk_dir=f.root/('walk' if graph_available else 'missing-walk'),shape_dir=f.root/'missing-shapes',clock=lambda:NOW,model_factory=deny,live_factory=deny)
    try:
        with patch('transitsense.console.get_json',side_effect=deny):yield svc,f,calls
    finally:f.doCleanups()

def nearby_walk(svc,point=ORIGIN,**ex):return svc.dispatch('nearby-walk',{**point,**ex})

class WalkingBoardIntegration(unittest.TestCase):
    def test_map_discovery_keeps_geographic_and_mapped_distances_separate(self):
        with board_walk_fixture() as (svc, f, calls):
            result = svc.dispatch("nearby", dict(mode="bus", **ORIGIN, include_walk=True))
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(result["walking_status"], "ok")
            self.assertEqual(result["radius_m"], 1800)
            stop = result["candidates"][0]
            self.assertEqual(stop["stop_id"], "B0")
            self.assertGreater(stop["distance_m"], 0)
            with closing(sqlite3.connect(f.root / "walk" / "walk.sqlite3")) as conn:
                verify_path(conn, stop["walk"]["path"])
            # A stop without an indexed stop time cannot be offered.
            self.assertNotIn("BAD", [s["stop_id"] for s in result["candidates"]])
            self.assertFalse(calls)
            self.assertFalse(svc.memory_db.exists())

    def test_geographic_results_survive_no_snap_disconnection_and_missing_graph(self):
        for graph, point, status in ((False, ORIGIN, "unavailable"), (True, NO_PATH, "no_pin_snap")):
            with self.subTest(status=status), board_walk_fixture(graph_available=graph) as (svc, _, calls):
                r = svc.dispatch("nearby", dict(mode="bus", **point, include_walk=True))
                self.assertEqual(r["walking_status"], status, r)
                self.assertTrue(r["candidates"])
                self.assertTrue(all("walk" not in s and s["distance_m"] <= 1800 for s in r["candidates"]))
                self.assertFalse(calls)
        with board_walk_fixture() as (svc, f, _):
            svc.walk_dir = f.root / "disconnected"
            v11.create_walk_graph(svc.walk_dir, [v11.node(i, i, 0) for i in (-1, 0, 1, 2)],
                                  [v11.way([-1, 0]), v11.way([1, 2])])
            r = svc.dispatch("nearby", dict(mode="bus", **ORIGIN, include_walk=True))
            self.assertEqual(r["walking_status"], "no_supported_paths", r)
            self.assertNotIn("walk", r["candidates"][0])

    def test_board_radius_and_index_failures_do_not_infer_stops(self):
        with board_walk_fixture() as (svc, f, calls):
            payload = dict(mode="bus", **v11.point(0, 60), include_walk=True)
            result = svc.dispatch("nearby", payload)
            self.assertEqual(result["candidates"], [])
            self.assertEqual(result["walking_status"], "no_stops")
            self.assertEqual(svc.dispatch("nearby", {**payload, "include_walk": 1})["status"], "invalid_request")
            self.assertEqual(svc.dispatch("nearby", {**payload, "mode": "metro"})["status"], "invalid_request")
            svc.index_dir = f.root / "missing"
            self.assertEqual(svc.dispatch("nearby", payload)["status"], "unavailable")
            self.assertFalse(calls)

    def test_optional_sidecar_writers_do_not_hide_indexed_stops(self):
        with board_walk_fixture() as (svc, f, calls):
            payload = dict(mode="bus", **ORIGIN, include_walk=True)
            svc.shape_dir.mkdir()
            (svc.shape_dir / "bus-shapes.sqlite3-journal").touch()
            self.assertEqual(svc.dispatch("nearby", payload)["walking_status"], "ok")
            (svc.walk_dir / "walk.sqlite3-wal").touch()
            result = svc.dispatch("nearby", payload)
            self.assertEqual(result["walking_status"], "unavailable")
            self.assertEqual(result["candidates"][0]["stop_id"], "B0")
            self.assertNotIn("walk", result["candidates"][0])
            (f.root / "bus.sqlite3-journal").touch()
            self.assertEqual(svc.dispatch("nearby", payload)["status"], "unavailable")
            self.assertFalse(calls)

    def test_invalid_stop_ids_are_excluded_before_the_limit(self):
        with board_walk_fixture() as (svc, f, _):
            with closing(sqlite3.connect(f.root / "bus.sqlite3")) as db, db:
                for seq, sid in enumerate(("   ", "bad\u200d"), 101):
                    db.execute("INSERT INTO stops VALUES(?,?,?,?,?,?)",
                               (sid, "Invalid", ORIGIN["lat"], ORIGIN["lon"], None, 0))
                    db.execute("INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)",
                               ("invalid", seq, sid, 100, 100, 1, 0, 0))
            r = svc.dispatch("nearby", dict(mode="bus", **ORIGIN, include_walk=True, limit=1))
            self.assertEqual([s["stop_id"] for s in r["candidates"]], ["B0"])

    def test_directed_graph_and_exact_stop_gaps_not_joined(self):
        with board_walk_fixture() as (svc,f,calls):
            r=nearby_walk(svc)
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual(r['origin'],ORIGIN)
            self.assertEqual([c['stop_id'] for c in r['candidates']],['B0'])
            stop=r['candidates'][0];walk=stop['walk']
            self.assertGreater(walk['origin_snap_m'],0)
            self.assertGreater(walk['destination_snap_m'],0)
            self.assertGreater(walk['mapped_distance_m'],0)
            self.assertGreater(walk['mapped_walk_seconds'],0)
            self.assertNotEqual(walk['path'][0],ORIGIN)
            self.assertNotEqual((walk['path'][-1]['lat'],walk['path'][-1]['lon']),(stop['lat'],stop['lon']))
            with closing(sqlite3.connect(f.root/'walk'/'walk.sqlite3')) as conn, conn:verify_path(conn,walk['path'])
            board=svc.dispatch('stop-board',{'stop_id':stop['stop_id']})
            self.assertEqual(board['status'],'ok')
            self.assertEqual(board['live_status'],'not_evaluated')
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_no_supported_walk_and_explicit_distance_fallback(self):
        with board_walk_fixture() as (svc,f,calls):
            r=nearby_walk(svc,NO_PATH)
            self.assertEqual(r['status'],'no_supported_paths')
            self.assertEqual(r['candidates'],[])
            fallback=svc.dispatch('nearby',{'mode':'bus',**NO_PATH,'limit':5})
            self.assertEqual(fallback['status'],'ok')
            self.assertTrue(fallback['candidates'])
            self.assertTrue(all('walk' not in x for x in fallback['candidates']))
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_missing_graph_and_invalid_input_no_fallback_or_provider(self):
        with board_walk_fixture(graph_available=False) as (svc,f,calls):
            r=nearby_walk(svc);self.assertEqual(r['status'],'unavailable',r)
            self.assertEqual(r['candidates'],[])
            for bad in ({'lat':True,'lon':78.5},{'lat':0,'lon':0},{**ORIGIN,'limit':6},{**ORIGIN,'live':True}):
                self.assertEqual(svc.dispatch('nearby-walk',bad)['status'],'invalid_request')
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

if __name__=='__main__':unittest.main()
