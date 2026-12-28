"""Independent local-only nearby-walk API and topology security regressions."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock,patch
import json,sqlite3,unittest

from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA,INDEXES
from transitsense.walking import WalkingGraph,_build_graph_from_records,distance_m
from transitsense import walking,point_commutes

A=(17.4,78.5);B=(17.4005,78.5);C=(17.401,78.5);D=(17.4015,78.5);E=(17.402,78.5)
PUBLIC="FIXTURE_PUBLIC_STOP";REVERSE="FIXTURE_WRONG_DIRECTION";NO_PICK="FIXTURE_NO_PICKUP";TERMINUS="FIXTURE_TERMINUS"
IST=timezone(timedelta(hours=5,minutes=30))
def point(p):return {"lat":p[0],"lon":p[1]}

class NearbyWalkSecurity(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.graphdir=self.root/"graph";self.graphdir.mkdir();self.graph=self.graphdir/"walk.sqlite3"
        # A -> B -> C is a genuine directed foot path. D -> A cannot be used
        # in reverse. E is mapped through C but has no downstream boarding.
        _build_graph_from_records([(101,*A,{}),(202,*B,{}),(303,*C,{}),(404,*D,{}),(505,*E,{})],
            [([101,202,303,505],{"highway":"footway","oneway:foot":"yes"}),
             ([404,101],{"highway":"footway","oneway:foot":"yes"})],self.graph)
        self.index=self.root/"bus.sqlite3"
        with closing(sqlite3.connect(self.index)) as c,c:
            c.executescript(SCHEMA);c.executescript(INDEXES)
            c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-v22"),("sha256","a"*64),("source","fixture")])
            c.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",
              [(PUBLIC,"Public boardable",*C,None,0),(REVERSE,"Reverse only",*D,None,0),
               (NO_PICK,"No pickup",*B,None,0),(TERMINUS,"Terminus",*E,None,0)])
            c.execute("INSERT INTO routes VALUES (?,?,?)",("PRIVATE-ROUTE-ID","280","Fixture route"))
            for tid,start,pick in (("PRIVATE-TRIP-PUBLIC",PUBLIC,0),("PRIVATE-TRIP-REVERSE",REVERSE,0),("PRIVATE-TRIP-NOPICK",NO_PICK,1)):
                c.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(tid,"PRIVATE-ROUTE-ID","SERVICE","Fixture terminus",0))
                c.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[(tid,1,start,28800,28800,1,pick,0),(tid,2,TERMINUS,29000,29000,1,0,0)])
            c.execute("INSERT INTO calendar VALUES ('SERVICE',1,1,1,1,1,1,1,'20261225','20261225')")
        self.memory=self.root/"memory.sqlite3"
        self.provider=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("provider prohibited")))
        self.model=Mock(side_effect=AssertionError("model prohibited"))
        self.svc=ConsoleService(self.root,self.memory,clock=lambda:datetime(2026,12,25,8,tzinfo=IST),walk_dir=self.graphdir,model_factory=self.model)
        self.live=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("live prohibited")))
        self.history=self.enterContext(patch.object(point_commutes,"history_point_observations",side_effect=AssertionError("history prohibited")))
        self.record=self.enterContext(patch.object(point_commutes,"record_point_observation",side_effect=AssertionError("save prohibited")))
        self.baseline=self.memory.read_bytes() if self.memory.exists() else None
    def check(self,**fields):
        return self.svc.dispatch("nearby-walk",{**point(A),**fields})
    def offline(self,result=None):
        self.provider.assert_not_called();self.model.assert_not_called();self.live.assert_not_called()
        self.history.assert_not_called();self.record.assert_not_called()
        self.assertEqual(self.memory.read_bytes() if self.memory.exists() else None,self.baseline)
        self.assertFalse((self.root/"metro.sqlite3").exists())
        if result is not None:
            s=json.dumps(result)
            for disallowed in ("PRIVATE-","node_id","way_id","vehicle_id","trip_id","route_id","api_key","provider_url"):
                self.assertNotIn(disallowed,s)
    def test_exact_directional_edges_boardability_and_no_private_persistence(self):
        # Offset the request from the mapped road ~11m; the first path vertex
        # must be a true graph node, not the requested point or synthetic gap.
        p=(A[0]-.0001,A[1])
        r=self.check(**point(p))
        self.assertEqual(r["status"],"ok",r);self.assertEqual([c["stop_id"] for c in r["candidates"]],[PUBLIC])
        walk=r["candidates"][0]["walk"]
        self.assertEqual(walk["path"],[point(A),point(B),point(C)])
        self.assertGreater(walk["origin_snap_m"],0);self.assertLessEqual(walk["origin_snap_m"],30)
        self.assertEqual(walk["destination_snap_m"],0)
        self.assertEqual(walk["mapped_distance_m"],round(distance_m(A,B)+distance_m(B,C)))
        self.assertEqual(walk["evidence"]["sha256"],walking.SOURCE_SHA256)
        self.offline(r)
    def test_invalid_input_before_graph_or_index(self):
        with patch("transitsense.walking.WalkingGraph",side_effect=AssertionError("graph must not open")) as graph,patch.object(self.svc,"_index",side_effect=AssertionError("index must not open")) as idx:
            for fields in ({"lat":True},{"lon":"78.5"},{"lat":float("nan")},{"lon":float("inf")},{"lat":20},{"lon":79},{"limit":0},{"limit":6},{"limit":True},{"limit":1.1},{"mode":"metro"},{"remember":True},{"live":True},{"provider_url":"http://example.invalid"}):
                with self.subTest(fields=fields):
                    self.assertEqual(self.check(**fields)["status"],"invalid_request")
            graph.assert_not_called();idx.assert_not_called()
        self.offline()
    def test_wrong_graph_metadata_rejected_before_path(self):
        with closing(sqlite3.connect(self.graph)) as c,c:c.execute("UPDATE metadata SET value='invalid' WHERE key='sha256'")
        with patch.object(WalkingGraph,"route",side_effect=AssertionError("no path")) as route:
            r=self.check();self.assertEqual(r["status"],"unavailable",r);route.assert_not_called()
        self.offline(r)
    def test_graph_changed_during_path_discards_all_candidates(self):
        original=WalkingGraph.route
        def route(graph,*args,**kw):
            result=original(graph,*args,**kw)
            with closing(sqlite3.connect(self.graph)) as c,c:c.execute("UPDATE metadata SET value='invalid' WHERE key='sha256'")
            return result
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=route):
            r=self.check()
        self.assertEqual(r["status"],"unavailable",r);self.assertEqual(r.get("candidates",[]),[])
        self.offline(r)
    def test_graph_edge_changes_with_unchanged_archive_digest_discard_result(self):
        original=WalkingGraph.route
        def route(graph,*args,**kw):
            result=original(graph,*args,**kw)
            if result is not None:
                # A locally changed derived graph retains old archive metadata.
                with closing(sqlite3.connect(self.graph)) as c,c:
                    c.execute("DELETE FROM edges WHERE src=202 AND dst=303")
            return result
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=route):
            r=self.check()
        self.assertIn(r["status"],("unavailable","no_supported_paths","partial_no_supported_paths"),r)
        self.assertEqual(r.get("candidates",[]),[])
        self.offline(r)

    def test_exact_30m_snap_limit_not_a_straight_connector(self):
        p=(A[0]-.00029,A[1]) # approx 32m from closest node
        r=self.check(**point(p))
        self.assertNotEqual(r["status"],"ok",r);self.assertEqual(r.get("candidates",[]),[])
        self.offline(r)
    def test_malformed_route_proof_and_wrong_source_rejected(self):
        original=WalkingGraph.route
        for attempt in ("wrong_digest","wrong_source","straight_shortcut","reverse","raw_graph_id","wrong_distance","wrong_snap","outside"):
            def route(graph,*args,**kw):
                result=original(graph,*args,**kw)
                if result is None:return None
                if attempt=="wrong_digest":result["evidence"]["sha256"]="b"*64
                elif attempt=="wrong_source":result["evidence"]["source"]="https://example.invalid"
                elif attempt=="straight_shortcut":result["path"]=[result["path"][0],result["path"][-1]]
                elif attempt=="reverse":result["path"].reverse()
                elif attempt=="raw_graph_id":result["path"][0]["node_id"]=101
                elif attempt=="wrong_distance":result["distance_m"]=1
                elif attempt=="wrong_snap":result["origin_snap_m"]=28
                else:result["path"][1]["lat"]=0
                return result
            with self.subTest(attempt=attempt),patch.object(WalkingGraph,"route",autospec=True,side_effect=route):
                r=self.check()
                if attempt=="raw_graph_id":
                    self.assertEqual(r["status"],"ok",r)
                    self.assertNotIn("node_id",json.dumps(r))
                else:
                    self.assertNotEqual(r["status"],"ok",r)
                    self.assertEqual(r.get("candidates",[]),[])
                self.offline(r)
    def test_duplicate_coordinate_nodes_do_not_join_disconnected_paths(self):
        graph=WalkingGraph(self.graphdir)
        trusted=graph.route(point(A),point(C),max_distance_m=1800,max_snap_m=30)
        self.assertIsNotNone(trusted)
        with closing(sqlite3.connect(self.graph)) as c,c:
            c.execute("DELETE FROM edges WHERE src=202 AND dst=303")
            c.execute("INSERT INTO nodes VALUES (?,?,?,1)",(777,*B))
            c.execute("INSERT INTO edges VALUES (?,?,?)",(777,303,distance_m(B,C)))
        actual=self.check()
        self.assertEqual(actual["candidates"],[]);self.offline(actual)
        # Geometrically plausible coordinates from two incompatible node
        # identities are not a directed path and must not be stitched.
        with patch.object(WalkingGraph,"route",return_value=trusted):
            forged=self.check()
        self.assertEqual(forged["candidates"],[]);self.offline(forged)

    def test_result_path_work_and_elapsed_caps(self):
        # Add more distinct boardable indexed stops at the same public graph
        # node: the deterministic shortlist must never call all of them.
        with closing(sqlite3.connect(self.index)) as c,c:
            for i in range(12):
                sid=f"PUBLIC-EXTRA-{i:02d}";tid=f"PRIVATE-EXTRA-{i:02d}"
                c.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",(sid,sid,*C,None,0))
                c.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(tid,"PRIVATE-ROUTE-ID","SERVICE","Fixture terminus",0))
                c.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[(tid,1,sid,28800,28800,1,0,0),(tid,2,TERMINUS,29000,29000,1,0,0)])
        original=WalkingGraph.route
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=original) as route:
            r=self.check(limit=5)
        self.assertEqual(r["status"],"ok",r)
        self.assertLessEqual(route.call_count,10);self.assertEqual(len(r["candidates"]),5)
        self.assertTrue(r["coverage"]["search_truncated"],r)
        self.offline(r)
        # Clock injection expires soft budget before first path; never label
        # partial negative as exhaustive no-route evidence.
        with patch("transitsense.walk_to_stops.monotonic",side_effect=[0.,6.,6.,6.,6.]),patch.object(WalkingGraph,"route",side_effect=AssertionError("must not path")) as route:
            r=self.check(limit=1)
        self.assertEqual(r["status"],"partial_no_supported_paths",r)
        self.assertEqual(r["candidates"],[]);self.assertTrue(r["coverage"]["search_truncated"])
        route.assert_not_called();self.offline(r)

    def test_http_origin_token_host_no_get_or_query(self):
        import http.client,threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        server=make_server(self.root,self.memory,port=0,service=self.svc)
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.01},daemon=True);thread.start()
        def stop():server.shutdown();thread.join(5);server.server_close()
        self.addCleanup(stop)
        port=server.server_address[1];origin=f"http://127.0.0.1:{port}"
        def req(method,path,payload=None,headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as cx:
                cx.request(method,path,body=json.dumps(payload) if payload is not None else None,headers=headers or {})
                with closing(cx.getresponse()) as r:return r.status,r.read()
        status,body=req("GET","/");self.assertEqual(status,200)
        parser=MetaParser();parser.feed(body.decode());headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        original=WalkingGraph.route
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=original) as route:
            for method,path,h in (("POST","/api/nearby-walk",{"Content-Type":"application/json"}),
                                   ("POST","/api/nearby-walk",{**headers,"Origin":"https://other.invalid"}),
                                   ("POST","/api/nearby-walk",{**headers,"Host":"other.invalid"}),
                                   ("GET","/api/nearby-walk",headers),
                                   ("POST","/api/nearby-walk?live=true",headers)):
                status,_=req(method,path,point(A),h)
                self.assertIn(status,(403,404,405));route.assert_not_called()
            status,body=req("POST","/api/nearby-walk",{**point(A),"live":True},headers)
            self.assertEqual(status,200);self.assertEqual(json.loads(body)["status"],"invalid_request");route.assert_not_called()
            status,body=req("POST","/api/nearby-walk",point(A),headers)
            r=json.loads(body);self.assertEqual(status,200);self.assertEqual(r["status"],"ok",r)
            self.assertLessEqual(route.call_count,10)
        self.offline(r)
