"""Independent local exact four-stop bus/walk change API security tests."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock,patch
import json,sqlite3,unittest

from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA,INDEXES
from transitsense import walking,point_commutes
from transitsense.walking import WalkingGraph,_build_graph_from_records,distance_m
IST=timezone(timedelta(hours=5,minutes=30))
BASE=datetime(2026,12,25,8,tzinfo=IST)
S=(17.39,78.5);A=(17.4,78.5);M=(17.401,78.5);B=(17.402,78.5);T=(17.42,78.5)
START="FIXTURE_START";ALIGHT="FIXTURE_ALIGHT";BOARD="FIXTURE_BOARD";DEST="FIXTURE_DEST"
PA="FIXTURE_PARENT_A";PB="FIXTURE_PARENT_B"

def point(p):return {"lat":p[0],"lon":p[1]}

class WalkTransferSecurity(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.graphdir=self.root/"graph";self.graphdir.mkdir();self.graph=self.graphdir/"walk.sqlite3"
        _build_graph_from_records([(101,*A,{}),(202,*M,{}),(303,*B,{})],
                                  [([101,202,303],{"highway":"footway","oneway:foot":"yes"})],self.graph)
        self.index=self.root/"bus.sqlite3"
        with closing(sqlite3.connect(self.index)) as c,c:
            c.executescript(SCHEMA);c.executescript(INDEXES)
            c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-v23"),("sha256","a"*64),("source","fixture")])
            c.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
                (START,"Fixture start",*S,None,0),(ALIGHT,"Fixture alight",*A,PA,0),(BOARD,"Fixture board",*B,PB,0),
                (DEST,"Fixture destination",*T,None,0),(PA,"Parent A",*A,None,1),(PB,"Parent B",*B,None,1)])
            c.executemany("INSERT INTO routes VALUES (?,?,?)",[("PRIVATE-ROUTE-1","280","Fixture first"),("PRIVATE-ROUTE-2","113","Fixture second")])
            c.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[("PRIVATE-TRIP-1","PRIVATE-ROUTE-1","SERVICE","Fixture alight",0),
                          ("PRIVATE-TRIP-2","PRIVATE-ROUTE-2","SERVICE","Fixture destination",0)])
            c.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
                ("PRIVATE-TRIP-1",1,START,29100,29100,1,0,0),("PRIVATE-TRIP-1",2,ALIGHT,29700,29700,1,0,0),
                ("PRIVATE-TRIP-2",1,BOARD,30600,30600,1,0,0),("PRIVATE-TRIP-2",2,DEST,31500,31500,1,0,0)])
            c.execute("INSERT INTO calendar VALUES ('SERVICE',1,1,1,1,1,1,1,'20261225','20261225')")
        self.memory=self.root/"memory.sqlite3"
        self.provider=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("provider forbidden")))
        self.model=Mock(side_effect=AssertionError("model forbidden"))
        self.svc=ConsoleService(self.root,self.memory,clock=lambda:BASE,walk_dir=self.graphdir,model_factory=self.model)
        self.live=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("live forbidden")))
        self.history=self.enterContext(patch.object(point_commutes,"history_point_observations",side_effect=AssertionError("history forbidden")))
        self.record=self.enterContext(patch.object(point_commutes,"record_point_observation",side_effect=AssertionError("save forbidden")))
        self.baseline=self.memory.read_bytes() if self.memory.exists() else None
    def write(self,sql,params=()):
        with closing(sqlite3.connect(self.index)) as c,c:c.execute(sql,params)
    def offline(self,r=None):
        self.provider.assert_not_called();self.model.assert_not_called();self.live.assert_not_called()
        self.history.assert_not_called();self.record.assert_not_called()
        self.assertEqual(self.memory.read_bytes() if self.memory.exists() else None,self.baseline)
        self.assertFalse((self.root/"metro.sqlite3").exists())
        if r is not None:
            s=json.dumps(r)
            for key in ('node_id','way_id','vehicle_id','api_key','provider_url','revision','raw_provider'):
                self.assertNotIn(key,s)
    def payload(self,**kw):
        return {"origin_id":START,"transfer_from_id":ALIGHT,"transfer_to_id":BOARD,"destination_id":DEST,
                "depart_at":BASE.isoformat(),**kw}
    def ask(self,**kw):
        return self.svc.dispatch("bus-walk-transfer",self.payload(**kw))
    def no_route(self,**kw):
        r=self.ask(**kw)
        self.assertNotEqual(r.get("status"),"ok",r)
        self.assertFalse(r.get("journeys"),r);self.offline(r)
        return r
    def test_real_dated_four_stop_directional_geometry_and_floor(self):
        r=self.ask();self.assertEqual(r["status"],"ok",r);self.assertTrue(r["journeys"])
        for j in r["journeys"]:
            first,second=j["legs"]
            self.assertEqual((first["from_stop_id"],first["to_stop_id"],second["from_stop_id"],second["to_stop_id"]),(START,ALIGHT,BOARD,DEST))
            self.assertEqual((first["service_date"],second["service_date"]),("2026-12-25","2026-12-25"))
            self.assertNotEqual(first["trip_id"],second["trip_id"])
            self.assertEqual(len(j["walks"]),1)
            walk=j["walks"][0];self.assertEqual(walk["path"],[point(A),point(M),point(B)])
            tr=j["transfer"];self.assertEqual(tr["kind"],"walking_stop_change")
            self.assertGreaterEqual(tr["min_total_seconds"],tr["mapped_walk_seconds"]+tr["assumed_gap_seconds"]+300)
            self.assertGreaterEqual(tr["actual_connection_seconds"],tr["min_total_seconds"])
            self.assertGreaterEqual((datetime.fromisoformat(second["departure"])-datetime.fromisoformat(first["arrival"])).total_seconds(),tr["min_total_seconds"])
        self.offline(r)
    def test_invalid_scope_fields_and_non_distinct_before_graph_or_planner_work(self):
        for extra in ({"origin_id":ALIGHT},{"transfer_from_id":BOARD},{"destination_id":START},
                      {"origin_id":True},{"transfer_from_id":""},{"destination_id":"\x00"},
                      {"depart_at":"08:00"},{"depart_at":None},{"depart_at":"2026-12-25T08:00:00+25:00"},
                      {"live":True},{"remember":True},{"network":"bus_only"},{"model":"x"},
                      {"provider_url":"https://example.invalid"},{"origin":point(S)},{"limit":10}):
            with self.subTest(extra=extra),patch.object(WalkingGraph,"route",side_effect=AssertionError("no work")) as route:
                r=self.ask(**extra);self.assertEqual(r["status"],"invalid_request",r)
                route.assert_not_called();self.offline(r)
    def test_parent_stop_unknown_stop_and_malformed_date_rejected(self):
        for extra in ({"transfer_from_id":PA},{"transfer_to_id":PB},{"origin_id":"not indexed"},{"destination_id":"bad"},{"depart_at":"2026-02-30T08:00:00+05:30"}):
            with self.subTest(extra=extra),patch.object(WalkingGraph,"route",side_effect=AssertionError("no work")) as route:
                r=self.no_route(**extra);route.assert_not_called()
    def test_pickup_dropoff_frequency_and_service_dates(self):
        checks=[
            ("UPDATE stop_times SET pickup_type=1 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=1","UPDATE stop_times SET pickup_type=0 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=1"),
            ("UPDATE stop_times SET drop_off_type=1 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=2","UPDATE stop_times SET drop_off_type=0 WHERE trip_id='PRIVATE-TRIP-1' AND sequence=2"),
            ("UPDATE stop_times SET pickup_type=1 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1","UPDATE stop_times SET pickup_type=0 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1"),
            ("UPDATE stop_times SET drop_off_type=1 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=2","UPDATE stop_times SET drop_off_type=0 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=2"),
            ("INSERT INTO frequencies VALUES ('PRIVATE-TRIP-1',29100,32000,600,0)","DELETE FROM frequencies"),
            ("INSERT INTO frequencies VALUES ('PRIVATE-TRIP-2',30600,34000,600,1)","DELETE FROM frequencies"),
            ("INSERT INTO calendar_dates VALUES ('SERVICE','20261225',2)","DELETE FROM calendar_dates")
        ]
        for mutation,undo in checks:
            with self.subTest(mutation=mutation):
                self.write(mutation)
                try:self.no_route()
                finally:self.write(undo)
        self.no_route(depart_at="2026-12-27T08:00:00+05:30")
    def test_prohibited_exact_and_parent_transfer_rules_dominate(self):
        for a,b in ((ALIGHT,BOARD),(PA,PB),(ALIGHT,PB),(PA,BOARD)):
            with self.subTest(a=a,b=b):
                self.write("INSERT INTO transfers VALUES (?,?,3,NULL)",(a,b))
                self.write("INSERT INTO transfers VALUES (?,?,2,500)",(ALIGHT,BOARD))
                try:self.no_route()
                finally:self.write("DELETE FROM transfers")
    def test_stricter_transfer_rule_and_insufficient_walk_plus_buffer(self):
        self.write("INSERT INTO transfers VALUES (?,?,2,901)",(PA,PB))
        try:self.no_route()
        finally:self.write("DELETE FROM transfers")
        self.write("UPDATE stop_times SET arrival=30100,departure=30100 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1")
        self.no_route() # 400 sec, less than 186 mapped + assumed 300.
    def test_no_reversed_or_fabricated_walk_and_source_changes_discard(self):
        original=WalkingGraph.route
        for variant in ("missing_edge","wrong_digest","reverse","source_changed"):
            def route(graph,*args,**kwargs):
                result=original(graph,*args,**kwargs)
                if result is None:return None
                if variant=="missing_edge":result["path"]=[result["path"][0],result["path"][-1]]
                elif variant=="wrong_digest":result["evidence"]["sha256"]="b"*64
                elif variant=="reverse":result["path"].reverse()
                else:
                    with closing(sqlite3.connect(self.graph)) as c,c:c.execute("DELETE FROM edges WHERE src=202 AND dst=303")
                return result
            with self.subTest(variant=variant),patch.object(WalkingGraph,"route",autospec=True,side_effect=route):
                self.no_route()
    def test_forged_dated_stop_occurrence_and_clock_not_promoted(self):
        from transitsense import routing
        original=routing.plan_journeys
        for key,value in (("from_sequence",99),("to_stop_id",BOARD),("service_date","2026-12-24"),
                          ("departure","2026-12-25T07:59:00+05:30"),("arrival","2026-12-25T08:10:00+05:30"),
                          ("direction_id",1),("route_id","forged")):
            def planner(conn,*args,**kwargs):
                r=original(conn,*args,**kwargs)
                for journey in r.get("journeys",[]):
                    journey["legs"][0][key]=value
                return r
            with self.subTest(key=key),patch("transitsense.routing.plan_journeys",side_effect=planner):
                self.no_route()

    def test_changed_bus_index_during_transfer_discards_all_options(self):
        original=WalkingGraph.route
        def changed(graph,*args,**kwargs):
            result=original(graph,*args,**kwargs)
            # Even a retained public archive digest cannot prove a local
            # mutated derived SQLite index was stable during planning.
            self.write("UPDATE stop_times SET departure=29900,arrival=29900 WHERE trip_id='PRIVATE-TRIP-2' AND sequence=1")
            return result
        with patch.object(WalkingGraph,"route",autospec=True,side_effect=changed):
            self.no_route()

    def test_deadline_never_guarantees_real_arrival(self):
        same=self.ask(arrive_by="2026-12-25T08:40:00+05:30")
        self.assertEqual(same["status"],"ok",same)
        self.assertTrue(all(j["scheduled_deadline_status"]=="after_schedule_only" for j in same["journeys"]),same)
        self.offline(same)
        self.no_route(arrive_by="2026-12-25T07:59:00+05:30")

    def test_graph_bound_and_missing_graph_do_not_infer_connector(self):
        self.write("UPDATE stops SET lat=17.4025 WHERE stop_id=?",(BOARD,)) # >30m actual snap
        self.no_route()
        self.write("UPDATE stops SET lat=? WHERE stop_id=?",(B[0],BOARD))
        self.graph.unlink();self.no_route()
    def test_http_requires_exact_origin_host_token_and_post(self):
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
            for method,path,h in (("POST","/api/bus-walk-transfer",{"Content-Type":"application/json"}),
                                   ("POST","/api/bus-walk-transfer",{**headers,"Origin":"https://other.invalid"}),
                                   ("POST","/api/bus-walk-transfer",{**headers,"Host":"other.invalid"}),
                                   ("GET","/api/bus-walk-transfer",headers),
                                   ("POST","/api/bus-walk-transfer?live=true",headers)):
                status,_=req(method,path,self.payload(),h)
                self.assertIn(status,(403,404,405));route.assert_not_called()
            status,body=req("POST","/api/bus-walk-transfer",self.payload(live=True),headers)
            self.assertEqual(status,200);self.assertEqual(json.loads(body)["status"],"invalid_request");route.assert_not_called()
            status,body=req("POST","/api/bus-walk-transfer",self.payload(),headers)
            r=json.loads(body);self.assertEqual(status,200);self.assertEqual(r["status"],"ok",r)
            self.assertEqual(route.call_count,1)
            self.offline(r)
