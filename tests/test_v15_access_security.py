"""Independent exact public anchor/access proof boundary (fictional local data)."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA
from transitsense import places
from transitsense.walking import _build_graph_from_records, distance_m

LANDMARK={"name":"Fixture Public Landmark","lat":17.3990,"lon":78.5,
          "kind":"attraction","coordinate_basis":"source_point"}
A=(17.4000,78.5000); B=(17.4010,78.5000); C=(17.4020,78.5000)
D=(17.4020,78.5010)
FOOT={"highway":"footway","oneway:foot":"yes"}


class AccessSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.walk=self.root/"walk";self.walk.mkdir()
        _build_graph_from_records([(1,*A,{}),(2,*B,{}),(3,*C,{}),(4,*D,{})],
                                  [([1,2,3],FOOT),([3,4],FOOT)],self.walk/"walk.sqlite3")
        with closing(sqlite3.connect(self.root/"bus.sqlite3")) as conn:
            conn.executescript(SCHEMA)
            conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-access"),
                              ("sha256","a"*64),("source","fixture")])
            conn.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",
                            [("platform","Fixture Stop",*C,None,0),("far","Far Stop",17.45,78.5,None,0)])
            conn.execute("INSERT INTO routes VALUES ('R','280','Fixture bus')")
            conn.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[("out","R","S","Far Stop",0),("in","R","S","Fixture Stop",1)])
            conn.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                             [("out",1,"platform",29000,29000,1,0,0),("out",2,"far",30000,30000,1,0,0),
                              ("in",1,"far",29000,29000,1,0,0),("in",2,"platform",30000,30000,1,0,0)])
            conn.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
            conn.commit()
        # Tiny actual named-place catalog, distinct from any user address.
        path=self.root/"gazetteer.geojson"
        path.write_text(json.dumps({"type":"FeatureCollection","features":[
            {"type":"Feature","properties":{"kind":"place","class":"attraction","name":LANDMARK["name"]},
             "geometry":{"type":"Point","coordinates":[LANDMARK["lon"],LANDMARK["lat"]]}}]}))
        self.enterContext(patch.object(places,"DATA_PATH",path))
        self.svc=ConsoleService(self.root,self.root/"memory.sqlite3",walk_dir=self.walk)
        self.provider=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("network not authorized")))
        self.model=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("live engine not authorized")))

    def query(self,**extra):
        return self.svc.dispatch("access-points",{"landmark":dict(LANDMARK),"side":"origin",
                                                "radius_m":400,"limit":5,**extra})
    def assert_no_side_effects(self):
        self.provider.assert_not_called();self.model.assert_not_called()
        self.assertFalse(self.svc.memory_db.exists())

    def test_forged_or_malformed_landmark_rejected(self):
        for landmark in (dict(LANDMARK,name="Private address"),dict(LANDMARK,lat=17.39901),
                         dict(LANDMARK,kind="hospital"),dict(LANDMARK,coordinate_basis="representative_point"),
                         dict(LANDMARK,lat=True),dict(LANDMARK,lon=float("nan")),
                         dict(LANDMARK,source="not verified"),{"name":"Fixture Public Landmark"}):
            with self.subTest(landmark=landmark):
                res=self.query(landmark=landmark)
                self.assertEqual(res.get("status"),"invalid_request",res)
        for fields in ({"side":"access"},{"radius_m":399},{"radius_m":True},{"radius_m":801},
                       {"limit":0},{"limit":6},{"limit":True},{"live":True},{"remember":True},
                       {"provider_url":"https://example.com"}):
            with self.subTest(fields=fields):
                res=self.query(**fields)
                self.assertEqual(res.get("status"),"invalid_request",res)
        self.assert_no_side_effects()

    def test_directed_candidate_proof_and_original_gap(self):
        for side,allowed in (("origin",{A,B}),("destination",{D})):
            with self.subTest(side=side):
                res=self.query(side=side)
                self.assertEqual(res["status"],"ok",res)
                candidates=res["candidates"]
                self.assertTrue(candidates,res)
                self.assertLessEqual(len(candidates),5)
                for candidate in candidates:
                    coord=(candidate["lat"],candidate["lon"])
                    self.assertIn(coord,allowed,candidate)
                    self.assertEqual(candidate["stop_id"],"platform")
                    path=[(p["lat"],p["lon"]) for p in candidate["proof_path"]]
                    self.assertGreater(len(path),1)
                    if side=="origin":
                        self.assertEqual(path[0],coord)
                        self.assertEqual(path[-1],C)
                    else:
                        self.assertEqual(path[0],C)
                        self.assertEqual(path[-1],coord)
                    # Only actual directed OSM edges may appear, not straight
                    # line between the public landmark and the candidate.
                    valid_edges={(A,B),(B,C),(C,D)}
                    self.assertTrue(all((a,b) in valid_edges for a,b in zip(path,path[1:])))
                    self.assertNotIn((LANDMARK["lat"],LANDMARK["lon"]),path)
                    self.assertAlmostEqual(candidate["straight_line_m"],
                                           distance_m((LANDMARK["lat"],LANDMARK["lon"]),coord),delta=1.1)
                    self.assertNotIn("node_id",candidate)
                    self.assertLessEqual(candidate["stop_snap_m"],30)
        self.assert_no_side_effects()

    def test_bound_and_missing_graph_remain_explicit(self):
        result=self.query(limit=1)
        self.assertEqual(result["status"],"ok",result)
        self.assertLessEqual(len(result["candidates"]),1)
        (self.walk/"walk.sqlite3").unlink()
        result=self.query()
        self.assertNotEqual(result.get("status"),"ok",result)
        self.assertFalse(result.get("candidates"),result)
        self.assert_no_side_effects()

    def test_bus_only_checked_route_needs_no_metro_and_does_not_write(self):
        E=(17.4030,78.5010)
        (self.walk/"walk.sqlite3").unlink()
        _build_graph_from_records([(1,*A,{}),(2,*B,{}),(3,*C,{}),(4,*D,{}),(5,*E,{})],
                                  [([1,2,3],FOOT),([3,4,5],FOOT)],self.walk/"walk.sqlite3")
        with closing(sqlite3.connect(self.root/"bus.sqlite3")) as conn:
            conn.execute("INSERT INTO stops VALUES ('near','Fixture Next Stop',?,?,NULL,0)",D)
            conn.execute("INSERT INTO trips VALUES ('direct','R','S','Fixture Next Stop',0)")
            conn.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
                ("direct",1,"platform",29400,29400,1,0,0),
                ("direct",2,"near",30000,30000,1,0,0)])
            conn.commit()
        self.assertFalse((self.root/"metro.sqlite3").exists())
        response=self.svc.dispatch("multimodal",{
            "network":"bus_only","origin":{"name":"Chosen public node A","lat":A[0],"lon":A[1]},
            "destination":{"name":"Chosen public node E","lat":E[0],"lon":E[1]},
            "depart_at":"2026-12-25T08:00:00+05:30","arrive_by":"09:00","live":False})
        self.assertEqual(response["status"],"ok",response)
        self.assertEqual(response.get("network"),"bus_only")
        self.assertTrue(response["journeys"])
        for j in response["journeys"]:
            self.assertEqual(len(j["legs"]),1)
            leg=j["legs"][0]
            self.assertEqual(leg["mode"],"bus")
            self.assertEqual(leg["route_id"],"R")
            self.assertEqual(leg["from_stop_id"],"platform")
            self.assertEqual(leg["to_stop_id"],"near")
        self.assertEqual(response["live_evidence"]["status"],"not_evaluated")
        self.assertFalse(response["saved_profile"])
        self.assert_no_side_effects()

    def test_actual_http_access_endpoint_token_origin_and_no_get(self):
        import http.client
        import threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        server=make_server(self.root,self.svc.memory_db,port=0,service=self.svc)
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":0.01},daemon=True)
        thread.start()
        def stop():
            server.shutdown();thread.join(5);server.server_close()
        self.addCleanup(stop)
        port=server.server_address[1];origin=f"http://127.0.0.1:{port}"
        def request(method,path,payload=None,headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as c:
                c.request(method,path,body=json.dumps(payload) if payload is not None else None,headers=headers or {})
                with closing(c.getresponse()) as r:return r.status,r.read()
        status,body=request("GET","/")
        self.assertEqual(status,200)
        parser=MetaParser();parser.feed(body.decode("utf-8"))
        headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        payload={"landmark":LANDMARK,"side":"origin","radius_m":400}
        for method,path,h,expected in (
            ("POST","/api/access-points",{"Content-Type":"application/json"},403),
            ("POST","/api/access-points",{**headers,"Origin":"https://other.example"},403),
            ("POST","/api/access-points",{**headers,"Host":"other.example"},403),
            ("GET","/api/access-points",headers,405),
            ("POST","/api/access-points?radius=800",headers,404)):
            status,_=request(method,path,payload,h)
            self.assertEqual(status,expected)
        status,body=request("POST","/api/access-points",payload,headers)
        self.assertEqual(status,200,body)
        data=json.loads(body)
        self.assertEqual(data["status"],"ok",data)
        self.assert_no_side_effects()

    def test_duplicate_same_coordinate_cannot_claim_wrong_network_node(self):
        # A second, disconnected node shares A's exact coordinates. Graph's
        # normal nearest snap uses lowest node identity. Choosing an offered
        # candidate by coordinates must remain reproducible by the planner.
        X=(17.4,78.499)
        (self.walk/"walk.sqlite3").unlink()
        _build_graph_from_records([(0,*A,{}),(1,*A,{}),(2,*B,{}),(3,*C,{}),(4,*D,{}),(5,*X,{})],
                                  [([1,2,3],FOOT),([3,4],FOOT),([0,5],FOOT)],self.walk/"walk.sqlite3")
        from transitsense.walking import WalkingGraph
        graph=WalkingGraph(self.walk)
        self.assertIsNone(graph.route({"lat":A[0],"lon":A[1]}, {"lat":C[0],"lon":C[1]},max_snap_m=30))
        result=self.query()
        self.assertEqual(result["status"],"ok",result)
        self.assertTrue(result["candidates"],result)
        for candidate in result["candidates"]:
            self.assertNotEqual((candidate["lat"],candidate["lon"]),A,
                                "Ambiguous coordinate cannot safely reproduce a different candidate graph identity")
            self.assertIsNotNone(graph.route(candidate,{"lat":C[0],"lon":C[1]},max_snap_m=30),candidate)
        self.assert_no_side_effects()
