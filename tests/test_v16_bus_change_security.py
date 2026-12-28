"""Independent local API guardrails for explicit one-bus-change point planning."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock
from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA, INDEXES
from transitsense.walking import _build_graph_from_records

A=(17.4,78.5); S=(17.401,78.5)
X=(17.44,78.5); T=(17.47,78.5); B=(17.471,78.5)
FOOT={"highway":"footway"}
def point(p):return {"lat":p[0],"lon":p[1]}

class BusChangeSecurityTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.walk=self.root/"walk";self.walk.mkdir()
        # Only access and egress edges. There is deliberately no pedestrian
        # connection to or around the exact middle bus stop.
        _build_graph_from_records([(1,*A,{}),(2,*S,{}),(3,*T,{}),(4,*B,{})],
                                  [([1,2],FOOT),([3,4],FOOT)],self.walk/"walk.sqlite3")
        self.db=self.root/"bus.sqlite3"
        self.changed=lambda sql,params=(): self.execute(sql,params)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.executescript(SCHEMA);cx.executescript(INDEXES)
            cx.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture"),("sha256","a"*64),("source","fixture")])
            cx.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
                ("S","Fixture Start",*S,None,0),("X","Exact change",*X,None,0),
                ("Y","Exact change",*X,None,0),("T","Fixture End",*T,None,0)])
            cx.executemany("INSERT INTO routes VALUES (?,?,?)",[("R1","1","First route"),("R2","2","Second route")])
            cx.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[("first","R1","SVC","Exact change",0),("second","R2","SVC","Fixture End",0)])
            cx.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
                ("first",1,"S",29400,29400,1,0,0),("first",2,"X",30000,30000,1,0,0),
                ("second",1,"X",30300,30300,1,0,0),("second",2,"T",31200,31200,1,0,0)])
            cx.execute("INSERT INTO calendar VALUES ('SVC',1,1,1,1,1,1,1,'20261225','20261225')")
        self.svc=ConsoleService(self.root,self.root/"memory.sqlite3",walk_dir=self.walk)
        self.remote=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("network forbidden")))
        self.live=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("live forbidden")))
        self.index=self.enterContext(patch.object(self.svc,"_index",wraps=self.svc._index))
    def execute(self,sql,params):
        with closing(sqlite3.connect(self.db)) as cx, cx:cx.execute(sql,params)
    def ask(self,**kw):
        return self.svc.dispatch("multimodal",{"origin":point(A),"destination":point(B),
            "depart_at":"2026-12-25T08:00:00+05:30","arrive_by":"09:00","network":"bus_only",
            "bus_transfers":1,"live":False,**kw})
    def assert_static_only(self):
        self.assertFalse((self.root/"metro.sqlite3").exists())
        self.assertTrue(all(c.args==("bus",) for c in self.index.call_args_list))
        self.remote.assert_not_called();self.live.assert_not_called()
        self.assertFalse(self.svc.memory_db.exists())
    def assert_no_journeys(self):
        res=self.ask()
        self.assertIn(res["status"],("no_route","ok","partial","no_supported_journey"),res)
        self.assertFalse(res.get("journeys"),res);self.assert_static_only()
    def test_exact_same_stop_change_has_no_fabricated_walk(self):
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"],r)
        for j in r["journeys"]:
            self.assertEqual(j["transfers"],1,j)
            a,b=j["legs"];self.assertEqual((a["mode"],b["mode"]),("bus","bus"))
            self.assertEqual((a["trip_id"],b["trip_id"]),("first","second"))
            self.assertEqual((a["to_stop_id"],b["from_stop_id"]),("X","X"))
            self.assertEqual((a["service_date"],b["service_date"]),("2026-12-25","2026-12-25"))
            aa=datetime.fromisoformat(a["arrival_window"][-1] if a.get("arrival_window") else a["arrival"])
            bd=datetime.fromisoformat(b["departure_window"][0] if b.get("departure_window") else b["departure"])
            self.assertGreaterEqual((bd-aa).total_seconds(),300)
            self.assertEqual([w["kind"] for w in j["walks"]],["access","egress"],j)
            transfer=j["transfer"]
            self.assertEqual(transfer["kind"],"same_stop_wait")
            self.assertEqual((transfer["from_stop_id"],transfer["to_stop_id"]),("X","X"))
            self.assertGreaterEqual(transfer["buffer_seconds"],300)
            self.assertGreaterEqual(transfer["actual_minimum_wait_seconds"],transfer["buffer_seconds"])
            self.assertIn(transfer["basis"],{"same_stop_assumed_buffer","gtfs_transfer","gtfs_transfer_assumed_buffer"})
            self.assertNotIn("path",transfer)
        self.assertFalse(r["saved_profile"])
        self.assertEqual(r["decision"]["state"],"schedule_only")
        self.assertEqual(r["decision"]["recommended_index"],0)
        for item in r["decision"]["candidate_assessments"]:
            self.assertTrue(item["same_stop_transfer"])
            self.assertFalse(item["live_transfer_verified"])
        self.assert_static_only()
    def test_explicit_direct_only_default_excludes_change(self):
        r=self.ask(bus_transfers=0);self.assertEqual(r.get("status"),"no_route",r);self.assertFalse(r.get("journeys"),r)
        r=self.svc.dispatch("multimodal",{"origin":point(A),"destination":point(B),
            "depart_at":"2026-12-25T08:00:00+05:30","network":"bus_only"})
        self.assertEqual(r.get("status"),"no_route",r)
        self.assertFalse(r.get("journeys"),r)
        self.assert_static_only()
    def test_proximity_never_invents_connection(self):
        self.changed("UPDATE stop_times SET stop_id='Y' WHERE trip_id='second' AND sequence=1")
        # Even exact coordinates plus same name are not the same indexed stop.
        self.changed("INSERT INTO transfers VALUES ('X','Y',0,300)")
        self.assert_no_journeys()
    def test_prohibited_transfer_and_short_buffer(self):
        self.changed("INSERT INTO transfers VALUES ('X','X',3,NULL)")
        self.assert_no_journeys()
        self.changed("DELETE FROM transfers")
        self.changed("UPDATE stop_times SET arrival=30299,departure=30299 WHERE trip_id='second' AND sequence=1")
        self.assert_no_journeys()
    def test_explicit_larger_minimum_and_pickup_dropoff(self):
        self.changed("INSERT INTO transfers VALUES ('X','X',2,420)")
        self.assert_no_journeys()
        self.changed("DELETE FROM transfers")
        self.changed("UPDATE stop_times SET pickup_type=1 WHERE trip_id='second' AND sequence=1")
        self.assert_no_journeys()
        self.changed("UPDATE stop_times SET pickup_type=0 WHERE trip_id='second' AND sequence=1")
        self.changed("UPDATE stop_times SET drop_off_type=1 WHERE trip_id='first' AND sequence=2")
        self.assert_no_journeys()
    def test_headway_latest_arrival_not_optimistic_earliest(self):
        self.changed("INSERT INTO frequencies VALUES ('first',29400,30600,300,0)")
        # First estimated window reaches transfer no earlier than 08:20,
        # no later than 08:25. 08:25 departure has zero conservative wait.
        self.assert_no_journeys()
        self.changed("UPDATE stop_times SET arrival=30600,departure=30600 WHERE trip_id='second' AND sequence=1")
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        a,b=r["journeys"][0]["legs"]
        self.assertEqual(a["timing_basis"],"frequency_estimated")
        self.assertGreaterEqual((datetime.fromisoformat(b["departure"])-datetime.fromisoformat(a["arrival_window"][1])).total_seconds(),300)
        self.assert_static_only()

    def test_single_dated_trip_loop_does_not_create_change(self):
        self.changed("DELETE FROM stop_times WHERE trip_id='second'")
        self.changed("DELETE FROM trips WHERE trip_id='second'")
        self.changed("INSERT INTO stop_times VALUES ('first',3,'X',30300,30300,1,0,0)")
        self.changed("INSERT INTO stop_times VALUES ('first',4,'T',31200,31200,1,0,0)")
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"])
        self.assertTrue(all(j["transfers"]==0 and len(j["legs"])==1 for j in r["journeys"]),r)
        self.assert_static_only()

    def test_calendar_removal_cannot_be_treated_as_current_service(self):
        self.changed("INSERT INTO calendar_dates VALUES ('SVC','20261225',2)")
        self.assert_no_journeys()

    def test_invalid_request_rejected_before_index_or_provider(self):
        for fields in ({"bus_transfers":True},{"bus_transfers":False},{"bus_transfers":2},
                       {"bus_transfers":-1},{"bus_transfers":"1"},{"bus_transfers":None},
                       {"network":"bus_metro","bus_transfers":1},{"network":"bus_metro","bus_transfers":0},{"remember":True},
                       {"provider_url":"https://example.invalid"},{"live":True,"bus_transfers":9}):
            with self.subTest(fields=fields):
                self.assertEqual(self.ask(**fields)["status"],"invalid_request")
        transient_scope={"network":"bus_only","bus_transfers":1}
        for endpoint,payload in (("save-point-commute",{"name":"fixture","origin":point(A),"destination":point(B),
                   "depart_time":"08:00","arrive_by":"09:00","bus_transfers":1}),
                  ("watch-start",{"name":"fixture","revision":"none",**transient_scope})):
            self.assertEqual(self.svc.dispatch(endpoint,payload)["status"],"invalid_request")
        self.index.assert_not_called();self.assert_static_only()
    def test_live_adapter_queries_each_exact_leg_without_raw_vehicle_data(self):
        self.live.side_effect=None
        engine=Mock()
        engine.check.return_value={"status":"route_observed","matched_buses":1,
                                   "vehicle_id":"fixture_private_vehicle","lat":17.4,"lon":78.5}
        self.live.return_value=engine
        r=self.ask(live=True);self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"])
        self.assertEqual(self.live.call_count,1)
        self.assertEqual(engine.check.call_count,2)
        seen=set()
        for call in engine.check.call_args_list:
            mode,single,_=call.args
            self.assertEqual(mode,"bus");self.assertEqual(len(single["legs"]),1)
            seen.add(single["legs"][0]["trip_id"])
        self.assertEqual(seen,{"first","second"})
        self.assertNotIn("fixture_private_vehicle",json.dumps(r))
        self.assertFalse(any(x.get("live_transfer_verified") is True for x in r["decision"]["candidate_assessments"]))
        self.assertFalse(self.svc.memory_db.exists());self.remote.assert_not_called()

    def test_loopback_http_rejects_cross_origin_and_bad_transfer_before_index(self):
        import http.client
        import threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        server=make_server(self.root,self.svc.memory_db,port=0,service=self.svc)
        thr=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":0.01},daemon=True);thr.start()
        def stop():server.shutdown();thr.join(5);server.server_close()
        self.addCleanup(stop)
        port=server.server_address[1];origin=f"http://127.0.0.1:{port}"
        def request(method,path,payload=None,headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as c:
                c.request(method,path,body=json.dumps(payload) if payload is not None else None,headers=headers or {})
                with closing(c.getresponse()) as r:return r.status,r.read()
        status,body=request("GET","/");self.assertEqual(status,200)
        parser=MetaParser();parser.feed(body.decode())
        headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        payload={"origin":point(A),"destination":point(B),"depart_at":"2026-12-25T08:00:00+05:30",
                 "network":"bus_only","bus_transfers":1,"live":False}
        status,_=request("POST","/api/multimodal",payload,{**headers,"Origin":"https://other.invalid"})
        self.assertEqual(status,403)
        status,body=request("POST","/api/multimodal",{**payload,"bus_transfers":True},headers)
        self.assertEqual(status,200,body) # application-level error envelope
        self.assertEqual(json.loads(body)["status"],"invalid_request")
        self.index.assert_not_called()
        status,body=request("POST","/api/multimodal",payload,headers)
        self.assertEqual(status,200,body)
        r=json.loads(body);self.assertEqual(r["status"],"ok")
        self.assertEqual(r["journeys"][0]["transfers"],1)
        self.assertFalse(r["saved_profile"])
        self.assert_static_only()
