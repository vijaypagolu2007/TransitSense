"""Independent v1.7 local profile migration, proof and watch security tests."""
from contextlib import closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from transitsense import places, point_commutes, memory
from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA, INDEXES
from transitsense.walking import _build_graph_from_records, distance_m
from transitsense.commutes import save_commute, get_commute

A=(17.4,78.5); S=(17.401,78.5); X=(17.44,78.5); T=(17.47,78.5); B=(17.471,78.5)
LANDMARK={"name":"Fixture Public Landmark","kind":"attraction","lat":17.399,"lon":78.5,"coordinate_basis":"source_point"}
FOOT={"highway":"footway"}
def point(x):return {"lat":x[0],"lon":x[1]}
GAP=round(distance_m((LANDMARK["lat"],LANDMARK["lon"]),A))
def metadata():return {"landmark":dict(LANDMARK),"gap_m":GAP}
DEPART="2026-12-25T08:00:00+05:30"

class SavedScopeSecurity(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.walk=self.root/"walk";self.walk.mkdir()
        _build_graph_from_records([(1,*A,{}),(2,*S,{}),(3,*T,{}),(4,*B,{})],
                                  [([1,2],FOOT),([3,4],FOOT)],self.walk/"walk.sqlite3")
        with closing(sqlite3.connect(self.root/"bus.sqlite3")) as cx,cx:
            cx.executescript(SCHEMA);cx.executescript(INDEXES)
            cx.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-v17"),("sha256","a"*64),("source","fixture")])
            cx.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
                ("S","Fixture Start",*S,None,0),("X","Exact change",*X,None,0),("T","Fixture End",*T,None,0)])
            cx.executemany("INSERT INTO routes VALUES (?,?,?)",[("R1","1","First route"),("R2","2","Second route")])
            cx.executemany("INSERT INTO trips VALUES (?,?,?,?,?)",[("first","R1","SVC","Exact change",0),("second","R2","SVC","Fixture End",0)])
            cx.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[
                ("first",1,"S",29400,29400,1,0,0),("first",2,"X",30000,30000,1,0,0),
                ("second",1,"X",30300,30300,1,0,0),("second",2,"T",31200,31200,1,0,0)])
            cx.execute("INSERT INTO calendar VALUES ('SVC',1,1,1,1,1,1,1,'20261225','20261225')")
        self.catalog=self.root/"gazetteer.geojson"
        self.catalog.write_text(json.dumps({"type":"FeatureCollection","features":[
            {"type":"Feature","properties":{"kind":"place","class":LANDMARK["kind"],"name":LANDMARK["name"]},
             "geometry":{"type":"Point","coordinates":[LANDMARK["lon"],LANDMARK["lat"]]}}]}))
        self.enterContext(patch.object(places,"DATA_PATH",self.catalog))
        self.db=self.root/"memory.sqlite3";self.now=datetime.fromisoformat(DEPART)-timedelta(minutes=5)
        self.model=Mock(side_effect=AssertionError("no model authorized"))
        self.remote=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("no provider authorized")))
        self.svc=ConsoleService(self.root,self.db,walk_dir=self.walk,clock=lambda:self.now,model_factory=self.model)
        self.live=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("no live authorized")))
    def save(self,**extra):
        return self.svc.dispatch("save-point-commute",{"name":"fixture","origin":point(A),"destination":point(B),
            "depart_time":"08:00","arrive_by":"09:00","network":"bus_only","bus_transfers":1,
            "access_points":{"origin":metadata()},**extra})
    def check(self,profile,**extra):
        return self.svc.dispatch("check-point-commute",{"name":profile["name"],"revision":profile["revision"],
            "depart_at":DEPART,"live":False,"remember":False,**extra})
    def assert_no_network(self):
        self.remote.assert_not_called();self.model.assert_not_called();self.live.assert_not_called()
    def require_saved(self,**extra):
        result=self.save(**extra);self.assertEqual(result["status"],"ok",result);return result["commute"]
    def test_invalid_scopes_and_forged_point_metadata_fail_before_writes(self):
        for changes in ({"network":"bus_metro"}, {"network":"unknown"}, {"network":True},
                        {"network":None},{"bus_transfers":True},{"bus_transfers":-1},{"bus_transfers":2},
                        {"bus_transfers":"1"},{"access_points":{"unexpected":metadata()}},
                        {"access_points":{"origin":{**metadata(),"gap_m":GAP+1}}},
                        {"access_points":{"origin":{**metadata(),"gap_m":0}}},
                        {"access_points":{"origin":{**metadata(),"gap_m":801}}},
                        {"access_points":{"origin":{**metadata(),"gap_m":True}}},
                        {"access_points":{"origin":{**metadata(),"proof_path":[]}}},
                        {"access_points":{"origin":{**metadata(),"landmark":{**LANDMARK,"name":"Private home"}}}},
                        {"access_points":{"origin":{**metadata(),"landmark":{**LANDMARK,"coordinate_basis":"representative_point"}}}},
                        {"access_points":{"origin":{**metadata(),"landmark":{**LANDMARK,"kind":"hospital"}}}},
                        {"access_points":{"origin":{**metadata(),"landmark":{**LANDMARK,"lat":17.39901}}}},
                        {"access_points":{"origin":{**metadata(),"landmark":{**LANDMARK,"lat":True}}}},
                        {"origin":point((A[0]+.00001,A[1])),
                         "access_points":{"origin":{**metadata(),"gap_m":round(distance_m((LANDMARK["lat"],LANDMARK["lon"]),(A[0]+.00001,A[1])))}}},
                        {"provider_url":"https://example.invalid"},{"live":True},{"remember":True}):
            with self.subTest(changes=changes):
                result=self.save(**changes)
                self.assertEqual(result["status"],"invalid_request",result)
                self.assertFalse(self.db.exists())
        self.assert_no_network()

    def test_scope_persists_exact_points_without_reselection_or_hidden_write(self):
        p=self.require_saved()
        self.assertEqual(p["network"],"bus_only");self.assertEqual(p["bus_transfers"],1)
        self.assertEqual(p["origin"],point(A));self.assertEqual(p["destination"],point(B))
        self.assertEqual(p["access_points"],{"origin":metadata()})
        self.assertRegex(p["revision"],r"^[0-9a-f]{32}$")
        old=self.db.read_bytes()
        self.assertEqual(self.require_saved(),p)
        # Read-only check must route the exact pinned selected points. No call
        # to candidate discovery, external provider, model or memory mutation.
        with patch("transitsense.access_points.suggest_access_points",side_effect=AssertionError("must not reselect")):
            checked=self.check(p)
        self.assertEqual(checked["status"],"ok",checked)
        self.assertEqual(checked["point_commute"],p)
        self.assertEqual(checked["network"],"bus_only")
        self.assertEqual(checked["bus_transfers"],1)
        self.assertEqual(checked["decision"]["state"],"schedule_only")
        self.assertTrue(checked["journeys"])
        self.assertEqual([l["route_id"] for l in checked["journeys"][0]["legs"]],["R1","R2"])
        self.assertEqual(self.db.read_bytes(),old)
        self.assertFalse((self.root/"metro.sqlite3").exists())
        self.assert_no_network()

    def test_stale_revision_and_scope_change_terminate_watch_before_provider(self):
        p=self.require_saved()
        result=self.check(p,remember=True)
        self.assertEqual(result["status"],"ok",result)
        self.assertTrue(result["remember_result"]["recorded"],result)
        self.assertEqual(len(result["point_history"]),1)
        started=self.svc.dispatch("watch-start",{"name":p["name"],"revision":p["revision"],"depart_at":DEPART})
        self.assertEqual(started["status"],"ok",started)
        sid=started["watch"]["id"]
        same=self.require_saved();self.assertEqual(same["revision"],p["revision"])
        self.assertEqual(len(point_commutes.history_point_observations(self.db,p["name"])),1)
        self.assertEqual(self.svc._watches.current(self.svc._epoch()).id,sid)
        changed=self.require_saved(bus_transfers=0)
        self.assertNotEqual(changed["revision"],p["revision"])
        self.assertEqual(point_commutes.history_point_observations(self.db,p["name"]),[])
        ended=self.svc.dispatch("watch-refresh",{"id":sid})
        self.assertEqual(ended["status"],"watch_ended",ended)
        before=self.db.read_bytes()
        stale=self.check(p,live=True,remember=True)
        self.assertEqual(stale["status"],"invalid_request",stale)
        for action,fields in (("watch-start",{"name":p["name"],"revision":p["revision"],"depart_at":DEPART}),
                              ("forget-point-commute",{"name":p["name"],"revision":p["revision"]})):
            self.assertEqual(self.svc.dispatch(action,fields)["status"],"invalid_request")
        self.assertEqual(self.db.read_bytes(),before)
        self.assert_no_network()

    def test_active_watch_keeps_scope_and_history_read_only(self):
        p=self.require_saved();before=self.db.read_bytes()
        start=self.svc.dispatch("watch-start",{"name":p["name"],"revision":p["revision"],"depart_at":DEPART})
        self.assertEqual(start["status"],"ok",start);sid=start["watch"]["id"]
        for key in ("origin","destination","access_points","path","proof_path"):
            self.assertNotIn(key,start["watch"])
        self.assert_no_network()
        self.live.side_effect=None
        engine=Mock()
        engine.check.return_value={"status":"route_observed","matched_buses":1,
                                   "vehicle_id":"fixture-private-bus","lat":A[0],"lon":A[1]}
        self.live.return_value=engine
        refreshed=self.svc.dispatch("watch-refresh",{"id":sid})
        self.assertEqual(refreshed["status"],"ok",refreshed)
        r=refreshed["result"]
        self.assertEqual(r["network"],"bus_only")
        self.assertEqual(r["bus_transfers"],1)
        self.assertEqual(r["point_commute"],p)
        self.assertEqual(self.live.call_count,1)
        self.assertEqual(engine.check.call_count,2)
        self.assertEqual({call.args[1]["legs"][0]["trip_id"] for call in engine.check.call_args_list},{"first","second"})
        self.assertNotIn("fixture-private-bus",json.dumps(refreshed))
        self.assertFalse(any(x.get("live_transfer_verified") is True for x in r["decision"]["candidate_assessments"]))
        self.assertEqual(self.db.read_bytes(),before)
        second=self.svc.dispatch("watch-refresh",{"id":sid})
        self.assertEqual(second["status"],"watch_wait",second)
        self.assertEqual(engine.check.call_count,2)
        self.assertEqual(self.svc.dispatch("watch-stop",{"id":sid})["status"],"ok")
        self.assertEqual(self.svc.dispatch("watch-refresh",{"id":sid})["status"],"watch_ended")
        self.assertEqual(engine.check.call_count,2)
        self.remote.assert_not_called();self.model.assert_not_called()
        self.assertEqual(self.db.read_bytes(),before)

    def test_lost_graph_or_gazetteer_refuses_saved_live_check_before_provider(self):
        p=self.require_saved();before=self.db.read_bytes()
        graph_file=self.walk/"walk.sqlite3"
        with closing(sqlite3.connect(graph_file)) as cx,cx:
            cx.execute("UPDATE nodes SET snap=0 WHERE lat=? AND lon=?",A)
        res=self.check(p,live=True,remember=True)
        self.assertIn(res["status"],{"invalid_request","unavailable"},res)
        self.assertEqual(self.db.read_bytes(),before)
        with closing(sqlite3.connect(graph_file)) as cx,cx:
            cx.execute("UPDATE nodes SET snap=1 WHERE lat=? AND lon=?",A)
        self.catalog.write_text('{"type":"FeatureCollection","features":[]}')
        res=self.check(p,live=True,remember=True)
        self.assertIn(res["status"],{"invalid_request","unavailable"},res)
        self.assertEqual(self.db.read_bytes(),before)
        self.assert_no_network()

    def test_derived_two_bus_memory_omits_private_payloads_and_rejects_bad_modes(self):
        p=self.require_saved()
        r=self.check(p,remember=True);self.assertEqual(r["status"],"ok",r)
        history=point_commutes.history_point_observations(self.db,p["name"])
        self.assertEqual(len(history),1)
        s=history[0]["summary"];self.assertEqual(s["modes"],["bus","bus"]);self.assertEqual(s["route_ids"],["R1","R2"])
        self.assertEqual(s["network"],"bus_only");self.assertEqual(s["bus_transfers"],1)
        enriched={**s,"vehicle_id":"private-vehicle","trip_id":"private-trip","proof_path":[point(A),point(S)],
                  "provider_notice":"private message","model_answer":"private answer","landmark":LANDMARK,
                  "scheduled_arrival_latest":"private ETA",
                  "counts":{**s["counts"],"private_count":77}}
        checked_at=history[0]["checked_at"]+1
        recorded=point_commutes.record_point_observation(self.db,p["name"],enriched,checked_at,p["revision"])
        self.assertTrue(recorded["recorded"],recorded)
        with closing(sqlite3.connect(self.db)) as cx:
            raw=cx.execute("SELECT summary FROM point_commute_history ORDER BY checked_at DESC LIMIT 1").fetchone()[0]
        for forbidden in ("private-vehicle","private-trip","proof_path","private message","private answer",
                          LANDMARK["name"],"private ETA","private_count","17.4","78.5"):
            self.assertNotIn(forbidden,raw)
        before=self.db.read_bytes()
        for changed in ({"modes":["bus","metro"]},{"bus_transfers":0},{"network":"bus_metro"},
                        {"feed_sha256":{"bus":"a"*64,"metro":"b"*64}}):
            with self.subTest(changed=changed):
                bad={**s,**changed}
                try:
                    result=point_commutes.record_point_observation(self.db,p["name"],bad,checked_at+1,p["revision"])
                    self.assertFalse(result["recorded"],result)
                except ValueError:
                    pass
        self.assertEqual(self.db.read_bytes(),before)
        self.assert_no_network()

    def test_real_legacy_schema_read_does_not_migrate_and_scope_save_preserves_legacy(self):
        exact=save_commute(self.db,"legacy","bus","S","T")
        revision="c"*32
        # Exact pre-scope schema. Explicit migration must preserve all original
        # rows and not reinterpret their previous mixed-mode defaults.
        with closing(sqlite3.connect(self.db)) as cx,cx:
            cx.executescript("""
              CREATE TABLE point_commutes(name TEXT PRIMARY KEY,mode TEXT NOT NULL CHECK(mode='multimodal'),
              origin_lat REAL NOT NULL,origin_lon REAL NOT NULL,origin_name TEXT,destination_lat REAL NOT NULL,
              destination_lon REAL NOT NULL,destination_name TEXT,depart_time TEXT,arrive_by TEXT,revision TEXT NOT NULL,
              CHECK(origin_lat != destination_lat OR origin_lon != destination_lon));
              CREATE TABLE point_commute_history(name TEXT NOT NULL REFERENCES point_commutes(name) ON DELETE CASCADE,
                  checked_at INTEGER NOT NULL,summary TEXT NOT NULL,recommendation_signature TEXT NOT NULL,
                  PRIMARY KEY(name,checked_at));
            """)
            cx.execute("INSERT INTO point_commutes VALUES ('legacy','multimodal',?,?,?,?,?,?,?,?,?)",
                       (*A,"Legacy Start",*B,"Legacy End","08:00","09:00",revision))
            legacy_summary={"decision_state":"schedule_only","recommendation":"bus","route_ids":["R1"],"modes":["bus"],
                           "deadline_status":"within_schedule_only","evidence_statuses":["not_checked"],
                           "counts":{},"source_timestamps":{},"feed_sha256":{"bus":"a"*64},
                           "walk_graph_sha256":"b"*64,"scope_key":"d"*64}
            # Old v1.6 signature algorithm does not have v1.7 network keys.
            keys=("decision_state","recommendation","route_ids","modes","deadline_status","feed_sha256","walk_graph_sha256","scope_key")
            signature=sha256(json.dumps({k:legacy_summary.get(k) for k in keys},sort_keys=True,separators=(",",":")).encode()).hexdigest()
            cx.execute("INSERT INTO point_commute_history VALUES ('legacy',?,?,?)",
                       (1000,json.dumps(legacy_summary),signature))
        before=self.db.read_bytes()
        p=point_commutes.get_point_commute(self.db,"legacy")
        self.assertEqual(p,{"name":"legacy","mode":"multimodal","origin":{**point(A),"name":"Legacy Start"},
                          "destination":{**point(B),"name":"Legacy End"},"depart_time":"08:00","arrive_by":"09:00","revision":revision})
        self.assertEqual(point_commutes.history_point_observations(self.db,"legacy"),
                         [{"checked_at":1000,"summary":legacy_summary,"recommendation_signature":signature}])
        self.assertEqual(self.db.read_bytes(),before)
        self.require_saved()
        self.assertEqual(point_commutes.get_point_commute(self.db,"legacy"),p)
        self.assertEqual(get_commute(self.db,"legacy"),exact)
        self.assertEqual(len(point_commutes.history_point_observations(self.db,"legacy")),1)
        self.assert_no_network()

    def test_actual_http_malformed_scope_and_cross_origin_no_writes(self):
        import http.client
        import threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        server=make_server(self.root,self.db,port=0,service=self.svc)
        thread=threading.Thread(target=server.serve_forever,kwargs={"poll_interval":.01},daemon=True);thread.start()
        def stop():server.shutdown();thread.join(5);server.server_close()
        self.addCleanup(stop)
        port=server.server_address[1];origin=f"http://127.0.0.1:{port}"
        def request(method,path,payload=None,headers=None):
            with closing(http.client.HTTPConnection("127.0.0.1",port,timeout=5)) as cx:
                cx.request(method,path,body=json.dumps(payload) if payload is not None else None,headers=headers or {})
                with closing(cx.getresponse()) as r:return r.status,r.read()
        status,body=request("GET","/");self.assertEqual(status,200)
        parser=MetaParser();parser.feed(body.decode())
        headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        body={"name":"fixture","origin":point(A),"destination":point(B),"network":"bus_only","bus_transfers":1,
              "depart_time":"08:00","arrive_by":"09:00","access_points":{"origin":metadata()}}
        for h in ({**headers,"Origin":"https://other.invalid"},{**headers,"Host":"other.invalid"},{"Content-Type":"application/json"}):
            status,_=request("POST","/api/save-point-commute",body,h);self.assertEqual(status,403)
            self.assertFalse(self.db.exists())
        status,response=request("POST","/api/save-point-commute",{**body,"bus_transfers":True},headers)
        self.assertEqual(status,200,response);self.assertEqual(json.loads(response)["status"],"invalid_request")
        self.assertFalse(self.db.exists())
        status,response=request("POST","/api/save-point-commute",body,headers)
        self.assertEqual(status,200,response);self.assertEqual(json.loads(response)["status"],"ok")
        self.assert_no_network()
