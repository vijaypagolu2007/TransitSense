"""Independent v3 automatic walking-transfer local security regressions."""
from contextlib import closing
from datetime import datetime
from unittest.mock import patch
import json,sqlite3,unittest
import test_v23_security as fixture
from transitsense import walking,routing
from transitsense.walking import WalkingGraph,distance_m

S,A,M,B,T=fixture.S,fixture.A,fixture.M,fixture.B,fixture.T
START,ALIGHT,BOARD,DEST=fixture.START,fixture.ALIGHT,fixture.BOARD,fixture.DEST
PA,PB=fixture.PA,fixture.PB
BASE=fixture.BASE
ACTION="auto-bus-walk-transfer"

class AutomaticSecurity(unittest.TestCase):
    # Reuse the dated independent two-trip test fixture, not its test methods.
    setUp=fixture.WalkTransferSecurity.setUp
    write=fixture.WalkTransferSecurity.write
    offline=fixture.WalkTransferSecurity.offline
    def payload(self,**kw):
        return {"origin_id":START,"destination_id":DEST,"depart_at":BASE.isoformat(),**kw}
    def ask(self,**kw):return self.svc.dispatch(ACTION,self.payload(**kw))
    def no_options(self,**kw):
        r=self.ask(**kw);self.assertNotEqual(r.get("status"),"ok",r);self.assertFalse(r.get("journeys"),r)
        self.offline(r);return r
    def assert_walking_journey(self,j):
        first,second=j["legs"]
        self.assertEqual((first["from_stop_id"],first["to_stop_id"],second["from_stop_id"],second["to_stop_id"]),(START,ALIGHT,BOARD,DEST))
        self.assertEqual((first["service_date"],second["service_date"]),("2026-12-25","2026-12-25"))
        self.assertNotEqual(first["trip_id"],second["trip_id"])
        self.assertEqual(len(j["walks"]),1)
        self.assertEqual(j["walks"][0]["path"],[fixture.point(A),fixture.point(M),fixture.point(B)])
        tr=j["transfer"];self.assertEqual(tr["kind"],"walking_stop_change")
        self.assertGreaterEqual(tr["min_total_seconds"],tr["mapped_walk_seconds"]+tr["assumed_gap_seconds"]+300)
        self.assertGreaterEqual(tr["actual_connection_seconds"],tr["min_total_seconds"])
        self.assertGreaterEqual((datetime.fromisoformat(second["departure"])-datetime.fromisoformat(first["arrival"])).total_seconds(),tr["min_total_seconds"])
    def test_automatic_route_discovery_exact_dated_path_and_conservative_wait(self):
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"])
        for j in r["journeys"]:self.assert_walking_journey(j)
        self.offline(r)
    def test_strict_api_fields_and_invalid_scope_before_local_work(self):
        bad=[{"origin_id":DEST},{"origin_id":True},{"origin_id":None},{"origin_id":""},{"origin_id":"\x00"},
             {"destination_id":"X"*257},{"depart_at":"08:00"},{"depart_at":None},{"depart_at":"2026-12-25T08:00:00+25:00"},
             {"live":True},{"remember":True},{"model":"x"},{"network":"bus_only"},{"origin":fixture.point(S)},
             {"transfer_from_id":ALIGHT},{"transfer_to_id":BOARD},{"provider_url":"https://example.invalid"},{"limit":100},
             {"arrive_by":"2026-12-25T07:59:00+05:30"},{"arrive_by":"2026-12-27T08:00:00+05:30"}]
        with patch.object(WalkingGraph,"route",side_effect=AssertionError("No path allowed")) as paths,patch.object(self.svc,"_index",side_effect=AssertionError("No index allowed")) as idx:
            for extra in bad:
                with self.subTest(extra=extra):self.assertEqual(self.ask(**extra)["status"],"invalid_request")
            paths.assert_not_called();idx.assert_not_called()
        self.offline()
    def test_missing_or_parent_exact_endpoints_never_inferred(self):
        for extra in ({"origin_id":PA},{"destination_id":PB},{"origin_id":"missing"},{"destination_id":"unknown"}):
            with self.subTest(extra=extra),patch.object(WalkingGraph,"route",side_effect=AssertionError("No route allowed")) as route:
                self.no_options(**extra);route.assert_not_called()
    def test_service_day_pickup_dropoff_frequency_and_inadequate_wait(self):
        cases=[
            ("UPDATE stop_times SET pickup_type=1 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=1","UPDATE stop_times SET pickup_type=0 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=1"),
            ("UPDATE stop_times SET drop_off_type=1 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=2","UPDATE stop_times SET drop_off_type=0 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=2"),
            ("UPDATE stop_times SET pickup_type=1 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1","UPDATE stop_times SET pickup_type=0 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1"),
            ("UPDATE stop_times SET drop_off_type=1 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=2","UPDATE stop_times SET drop_off_type=0 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=2"),
            ("INSERT INTO frequencies VALUES ('PRIVATE-TRIP-1',29100,32000,600,0)","DELETE FROM frequencies"),
            ("INSERT INTO frequencies VALUES ('PRIVATE-TRIP-2',30600,34000,600,1)","DELETE FROM frequencies"),
            ("INSERT INTO calendar_dates VALUES ('SERVICE','20261225',2)","DELETE FROM calendar_dates"),
            ("UPDATE stop_times SET departure=30100,arrival=30100 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1","UPDATE stop_times SET departure=30600,arrival=30600 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1")
        ]
        for mutate,revert in cases:
            with self.subTest(mutate=mutate):
                self.write(mutate)
                try:self.no_options()
                finally:self.write(revert)
        self.no_options(depart_at="2026-12-27T08:00:00+05:30")
    def test_previous_service_day_over_midnight_preserves_exact_instance(self):
        self.write("UPDATE stop_times SET departure=departure+86400,arrival=arrival+86400")
        r=self.ask(depart_at="2026-12-26T08:00:00+05:30",arrive_by="2026-12-26T08:40:00+05:30")
        self.assertEqual(r["status"],"ok",r);self.assertTrue(r["journeys"])
        for j in r["journeys"]:
            self.assert_walking_journey(j)
            self.assertTrue(all(l["departure"].startswith("2026-12-26") for l in j["legs"]))
            self.assertEqual(j["scheduled_deadline_status"],"after_schedule_only")
        self.assertIsNone(r["recommended_index"]);self.offline(r)

    def test_exact_or_parent_forbidden_overrides_permissive_and_strict_minimum(self):
        for a,b in ((ALIGHT,BOARD),(PA,PB),(ALIGHT,PB),(PA,BOARD)):
            with self.subTest(a=a,b=b):
                self.write("INSERT INTO transfers VALUES (?,?,3,NULL)",(a,b))
                self.write("INSERT INTO transfers VALUES (?,?,2,500)",(ALIGHT,BOARD))
                try:self.no_options()
                finally:self.write("DELETE FROM transfers")
        self.write("INSERT INTO transfers VALUES (?,?,2,901)",(PA,PB))
        self.no_options()
    def test_fake_collinear_shortcut_wrong_digest_reversed_or_raw_node_stripping(self):
        original=WalkingGraph.route
        for attempt in ("shortcut","reverse","wrong_digest","wrong_distance","node_id"):
            def route(graph,*args,**kwargs):
                r=original(graph,*args,**kwargs)
                if r is None:return None
                if attempt=="shortcut":r["path"]=[r["path"][0],r["path"][-1]]
                elif attempt=="reverse":r["path"].reverse()
                elif attempt=="wrong_digest":r["evidence"]["sha256"]="b"*64
                elif attempt=="wrong_distance":r["distance_m"]=1
                else:r["path"][0]["node_id"]=101
                return r
            with self.subTest(attempt=attempt),patch.object(WalkingGraph,"route",autospec=True,side_effect=route):
                if attempt=="node_id":
                    r=self.ask();self.assertEqual(r["status"],"ok",r);self.assertNotIn("node_id",json.dumps(r));self.offline(r)
                else:self.no_options()
    def test_changed_sources_discard_all_even_with_unchanged_archive_digest(self):
        original=WalkingGraph.route
        def replace_graph(graph,*args,**kwargs):
            r=original(graph,*args,**kwargs)
            with closing(sqlite3.connect(self.graph)) as c,c:c.execute("DELETE FROM edges WHERE src=202 AND dst=303")
            return r
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=replace_graph):
            self.no_options()
        with closing(sqlite3.connect(self.graph)) as c,c:c.execute("INSERT INTO edges VALUES (202,303,?)",(distance_m(M,B),))
        def replace_bus(graph,*args,**kwargs):
            r=original(graph,*args,**kwargs)
            self.write("UPDATE stop_times SET departure=30100,arrival=30100 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1")
            return r
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=replace_bus):
            self.no_options()
    def test_direct_leg_can_survive_missing_graph_but_no_fake_transfer(self):
        self.write("INSERT INTO trips VALUES ('DIRECT','PRIVATE-ROUTE-1','SERVICE','Destination',0)")
        self.write("INSERT INTO stop_times VALUES ('DIRECT',1,?,29100,29100,1,0,0)",(START,))
        self.write("INSERT INTO stop_times VALUES ('DIRECT',2,?,31500,31500,1,0,0)",(DEST,))
        self.graph.unlink()
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"])
        for j in r["journeys"]:
            self.assertEqual(len(j["legs"]),1);self.assertFalse(j.get("walks"));self.assertFalse(j.get("transfer"))
            self.assertEqual(j["legs"][0]["trip_id"],"DIRECT")
        self.assertTrue(r["coverage"]["search_truncated"],r)
        self.offline(r)
    def test_scope_change_does_not_keep_prior_direct_result(self):
        self.write("INSERT INTO trips VALUES ('DIRECT','PRIVATE-ROUTE-1','SERVICE','Destination',0)")
        self.write("INSERT INTO stop_times VALUES ('DIRECT',1,?,29100,29100,1,0,0)",(START,))
        self.write("INSERT INTO stop_times VALUES ('DIRECT',2,?,31500,31500,1,0,0)",(DEST,))
        original=WalkingGraph.route
        def change(graph,*args,**kwargs):
            r=original(graph,*args,**kwargs)
            with closing(sqlite3.connect(self.graph)) as c,c:c.execute("UPDATE metadata SET value='invalid' WHERE key='sha256'")
            return r
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=change):
            r=self.no_options()
        self.assertIsNone(r.get("recommended_index"))
        self.assertIsNone(r.get("selected"))

    def test_graph_caps_and_no_fabrication_nearby(self):
        self.write("UPDATE stops SET lat=17.4025 WHERE stop_id=?",(BOARD,)) # actual snap >30m
        self.no_options()
        self.write("UPDATE stops SET lat=? WHERE stop_id=?",(B[0],BOARD))
        self.graph.unlink();self.no_options()
    def test_shortlist_graph_and_output_caps_with_dense_candidate_pairs(self):
        # 6 x 6 distinct exact transfer IDs produce 36 potential pairs;
        # same geodesic coordinates do not entitle automatic all-pairs graph work.
        for side,coord,dep,arr in (("A",A,29100,29700),("B",B,30600,31500)):
            for i in range(6):
                sid=f"EXTRA-{side}-{i}";trip=f"PRIVATE-{side}-{i}"
                self.write("INSERT INTO stops VALUES (?,?,?,?,?,?)",(sid,sid,*coord,None,0))
                self.write("INSERT INTO trips VALUES (?,?,?,?,?)",(trip,"PRIVATE-ROUTE-1","SERVICE","Fixture",0))
                self.write("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",(trip,1,START if side=="A" else sid,dep,dep,1,0,0))
                self.write("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",(trip,2,sid if side=="A" else DEST,arr,arr,1,0,0))
        original=WalkingGraph.route
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=original) as calls:
            r=self.ask()
        self.assertEqual(r["status"],"ok",r)
        self.assertLessEqual(calls.call_count,6)
        self.assertLessEqual(len(r["journeys"]),3)
        self.assertTrue(r["coverage"]["search_truncated"],r)
        self.offline(r)

    def test_http_requires_origin_host_token_post_and_no_query(self):
        import http.client,threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        server=make_server(self.root,self.memory,port=0,service=self.svc)
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.01},daemon=True);thread.start()
        def stop():server.shutdown();thread.join(5);server.server_close()
        self.addCleanup(stop)
        port=server.server_address[1];origin=f"http://127.0.0.1:{port}";path="/api/"+ACTION
        def req(method,path,payload=None,headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as cx:
                cx.request(method,path,body=json.dumps(payload) if payload is not None else None,headers=headers or {})
                with closing(cx.getresponse()) as r:return r.status,r.read()
        status,body=req("GET","/");self.assertEqual(status,200)
        parser=MetaParser();parser.feed(body.decode());headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        original=WalkingGraph.route
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=original) as route:
            for method,target,h in (("POST",path,{"Content-Type":"application/json"}),("POST",path,{**headers,"Origin":"https://other.invalid"}),
                                   ("POST",path,{**headers,"Host":"other.invalid"}),("GET",path,headers),("POST",path+"?live=true",headers)):
                status,_=req(method,target,self.payload(),h);self.assertIn(status,(403,404,405));route.assert_not_called()
            status,body=req("POST",path,self.payload(live=True),headers);self.assertEqual(status,200)
            self.assertEqual(json.loads(body)["status"],"invalid_request");route.assert_not_called()
            status,body=req("POST",path,self.payload(),headers);r=json.loads(body)
            self.assertEqual(status,200);self.assertEqual(r["status"],"ok",r)
            self.assertLessEqual(route.call_count,6)
            self.offline(r)
