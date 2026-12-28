"""Independent v2.1 saved departure comparison security; fictional local sources."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

from transitsense import places,point_commutes
from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA,INDEXES
from transitsense.walking import _build_graph_from_records,distance_m

IST=timezone(timedelta(hours=5,minutes=30))
BASE=datetime(2026,12,25,23,50,tzinfo=IST);DEADLINE=datetime(2026,12,26,0,40,tzinfo=IST)
A=(17.4,78.5);S=(17.401,78.5);T=(17.47,78.5);B=(17.471,78.5)
LANDMARK={"name":"Fixture Public Landmark","kind":"attraction","lat":17.399,"lon":78.5,"coordinate_basis":"source_point"}
ORIGIN="PRIVATE-ORIGIN-STOP";DEST="PRIVATE-DEST-STOP";R="PRIVATE-ROUTE-ID"
def point(p):return {"lat":p[0],"lon":p[1]}
def access():return {"landmark":dict(LANDMARK),"gap_m":round(distance_m((LANDMARK["lat"],LANDMARK["lon"]),A))}

class AdvisorSecurityTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.graph=self.root/"walk";self.graph.mkdir()
        _build_graph_from_records([(1,*A,{}),(2,*S,{}),(3,*T,{}),(4,*B,{})],
            [([1,2],{"highway":"footway"}),([3,4],{"highway":"footway"})],self.graph/"walk.sqlite3")
        self.index=self.root/"bus.sqlite3"
        with closing(sqlite3.connect(self.index)) as c,c:
            c.executescript(SCHEMA);c.executescript(INDEXES)
            c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version","fixture-v21"),("sha256","a"*64),("source","fixture")])
            c.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[(ORIGIN,"Public fixture start",*S,None,0),(DEST,"Public fixture end",*T,None,0)])
            c.execute("INSERT INTO routes VALUES (?,?,?)",(R,"280","Public fixture route"))
            for tid,dep,arr in (("PRIVATE-TRIP-FIRST",23*3600+55*60,24*3600+30*60),
                                ("PRIVATE-TRIP-SECOND",24*3600+10*60,24*3600+37*60),
                                ("PRIVATE-TRIP-THIRD",24*3600+25*60,24*3600+50*60)):
                c.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(tid,R,"SERVICE","Public fixture end",0))
                c.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",[(tid,1,ORIGIN,dep,dep,1,0,0),(tid,2,DEST,arr,arr,1,0,0)])
            c.execute("INSERT INTO calendar VALUES ('SERVICE',1,1,1,1,1,1,1,'20261225','20261225')")
        self.catalog=self.root/"gazetteer.geojson"
        self.catalog.write_text(json.dumps({"type":"FeatureCollection","features":[
            {"type":"Feature","properties":{"kind":"place","class":LANDMARK["kind"],"name":LANDMARK["name"]},
             "geometry":{"type":"Point","coordinates":[LANDMARK["lon"],LANDMARK["lat"]]}}]}))
        self.enterContext(patch.object(places,"DATA_PATH",self.catalog))
        self.memory=self.root/"memory.sqlite3"
        self.model=Mock(side_effect=AssertionError("No model allowed"))
        self.remote=self.enterContext(patch("transitsense.console.get_json",side_effect=AssertionError("No provider allowed")))
        self.svc=ConsoleService(self.root,self.memory,clock=lambda:BASE,walk_dir=self.graph,model_factory=self.model)
        self.live=self.enterContext(patch.object(self.svc,"_new_live",side_effect=AssertionError("No live allowed")))
        self.history=self.enterContext(patch.object(point_commutes,"history_point_observations",side_effect=AssertionError("No history read")))
        self.remember=self.enterContext(patch.object(point_commutes,"record_point_observation",side_effect=AssertionError("No memory write")))
    def save(self,**extra):
        r=self.svc.dispatch("save-point-commute",{"name":"PRIVATE-PROFILE","origin":point(A),"destination":point(B),
              "depart_time":"23:50","arrive_by":"00:40","network":"bus_only","bus_transfers":0,
              "access_points":{"origin":access()},**extra})
        self.assertEqual(r["status"],"ok",r);return r["commute"]
    def compare(self,p,**extra):
        return self.svc.dispatch("departure-advisor",{"name":p["name"],"revision":p["revision"],"depart_at":BASE.isoformat(),**extra})
    def assert_offline(self,r=None):
        self.remote.assert_not_called();self.model.assert_not_called();self.live.assert_not_called()
        self.history.assert_not_called();self.remember.assert_not_called()
        self.assertFalse((self.root/"metro.sqlite3").exists())
        if r is not None:
            s=json.dumps(r)
            for raw in ("PRIVATE-","Fixture Public Landmark","17.4","78.5","trip_id","route_id","stop_id","proof_path","geometry","point_commute","revision","latitude","longitude","access_points"):
                # A user-visible revision mismatch error may contain the word
                # revision; the successful result must not include profiles.
                if raw=="revision" and r.get("status")!="ok":continue
                self.assertNotIn(raw,s)
    def test_actual_overnight_plan_uses_same_absolute_deadline_and_no_history_or_raw_ids(self):
        p=self.save();before=self.memory.read_bytes()
        original=self.svc._multimodal;calls=[]
        def planner(payload,**kw):
            calls.append(dict(payload))
            return original(payload,**kw)
        with patch.object(self.svc,"_multimodal",side_effect=planner),patch("transitsense.access_points.suggest_access_points",side_effect=AssertionError("No reselect")):
            result=self.compare(p)
        self.assertEqual(result["status"],"ok",result)
        self.assertEqual(result["arrive_by"],DEADLINE.isoformat())
        self.assertEqual([s["offset_minutes"] for s in result["slots"]],[0,15,30])
        self.assertEqual([c["depart_at"] for c in calls],[(BASE+timedelta(minutes=m)).isoformat() for m in (0,15,30)])
        self.assertTrue(all(c["arrive_by"]==DEADLINE.isoformat() and c["live"] is False and c["network"]=="bus_only" and c["bus_transfers"]==0 for c in calls))
        self.assertTrue(all(c["origin"]==point(A) and c["destination"]==point(B) for c in calls))
        self.assertEqual(self.memory.read_bytes(),before)
        self.assert_offline(result)
    def test_invalid_fields_scope_or_revision_rejected_before_any_planner(self):
        p=self.save();before=self.memory.read_bytes()
        with patch.object(self.svc,"_multimodal",side_effect=AssertionError("must not plan")) as planner:
            for fields in ({"revision":"stale"},{"revision":True},{"name":"missing"},
                           {"depart_at":"wrong"},{"depart_at":None},
                           {"depart_at":"2026-12-25T23:50:00+25:00"},
                           {"live":True},{"remember":True},{"network":"bus_only"},
                           {"bus_transfers":1},{"arrival_deadline":"00:55"},
                           {"arrive_by":"00:55"},{"origin":point(A)},
                           {"provider_url":"https://example.invalid"},{"model":"fixture"}):
                with self.subTest(fields=fields):
                    r=self.compare(p,**fields);self.assertEqual(r["status"],"invalid_request",r)
            planner.assert_not_called()
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline()
        # Non-bus-only legacy point profile and bus-only without deadline
        # must not be eligible for the saved scope comparison.
        legacy=point_commutes.save_point_commute(self.memory,"legacy",point(A),point(B),"23:50","00:40")
        no_deadline=self.save(name="no-deadline",arrive_by=None)
        with patch.object(self.svc,"_multimodal",side_effect=AssertionError("must not plan")) as planner:
            for profile in (legacy,no_deadline):
                self.assertEqual(self.compare(profile)["status"],"invalid_request")
            planner.assert_not_called()
        self.assert_offline()
    def test_no_sample_at_or_past_deadline(self):
        p=self.save(arrive_by="23:59");calls=[];base=self.svc._multimodal
        def planner(payload,**kwargs):calls.append(payload);return base(payload,**kwargs)
        with patch.object(self.svc,"_multimodal",side_effect=planner):
            r=self.compare(p)
        self.assertEqual(r["status"],"ok",r)
        self.assertEqual(len(calls),1)
        self.assertEqual([s["offset_minutes"] for s in r["slots"]],[0,15,30])
        self.assertTrue(all(s["status"]=="not_checked_after_deadline" for s in r["slots"][1:]),r)
        self.assert_offline(r)
    def test_profile_revisions_changing_mid_compare_clear_slots(self):
        p=self.save();base=self.svc._multimodal
        def planner(payload,**kw):
            result=base(payload,**kw)
            point_commutes.save_point_commute(self.memory,p["name"],point(A),point(B),"23:50","00:45",
                network="bus_only",bus_transfers=0,access_points={"origin":access()})
            return result
        with patch.object(self.svc,"_multimodal",side_effect=planner) as called:
            r=self.compare(p)
        self.assertEqual(r["status"],"scope_changed",r)
        self.assertEqual(r.get("slots"),[])
        self.assertIsNone(r.get("latest_sampled_fit_index"))
        self.assertEqual(called.call_count,1)
        self.assert_offline(r)
    def test_soft_budget_never_starts_next_sample_and_marks_unknown_coverage(self):
        p=self.save();before=self.memory.read_bytes();base=self.svc._multimodal
        with patch("transitsense.departure_advisor._clock",side_effect=[0.0,0.0,26.0,26.0]),patch.object(self.svc,"_multimodal",wraps=base) as called:
            r=self.compare(p)
        self.assertEqual(r["status"],"ok",r);self.assertEqual(called.call_count,1)
        self.assertEqual([s["status"] for s in r["slots"][1:]],["not_checked_budget","not_checked_budget"])
        self.assertTrue(r["coverage_partial"])
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline(r)

    def test_changed_index_identity_during_compare_clears_prior_fit(self):
        p=self.save();before=self.memory.read_bytes();base=self.svc._multimodal
        def planner(payload,**kw):
            result=base(payload,**kw)
            with closing(sqlite3.connect(self.index)) as c,c:
                c.execute("UPDATE metadata SET value=? WHERE key='sha256'",("b"*64,))
            return result
        with patch.object(self.svc,"_multimodal",side_effect=planner) as called:
            r=self.compare(p)
        self.assertEqual(r["status"],"scope_changed",r)
        self.assertEqual(r.get("slots"),[])
        self.assertIsNone(r.get("latest_sampled_fit_index"))
        self.assertLessEqual(called.call_count,2)
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline(r)

    def test_node_eligibility_loss_mid_compare_fails_closed_even_if_metadata_digest_unchanged(self):
        p=self.save();before=self.memory.read_bytes();base=self.svc._multimodal
        def planner(payload,**kw):
            result=base(payload,**kw)
            with closing(sqlite3.connect(self.graph/"walk.sqlite3")) as c,c:
                c.execute("UPDATE nodes SET snap=0 WHERE lat=? AND lon=?",A)
            return result
        with patch.object(self.svc,"_multimodal",side_effect=planner) as called:
            r=self.compare(p)
        self.assertEqual(r["status"],"scope_changed",r)
        self.assertEqual(r.get("slots"),[])
        self.assertIsNone(r.get("latest_sampled_fit_index"))
        self.assertEqual(called.call_count,1)
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline(r)

    def test_mismatched_returned_coordinates_and_unsafe_route_label_fail_closed(self):
        p=self.save();base=self.svc._multimodal
        def planner(payload,**kw):
            r=base(payload,**kw)
            r["origin"]={"lat":17.401,"lon":78.501}
            return r
        with patch.object(self.svc,"_multimodal",side_effect=planner) as called:
            r=self.compare(p)
        self.assertEqual(r["status"],"scope_changed",r)
        self.assertIsNone(r["latest_sampled_fit_index"]);self.assertEqual(r["slots"],[])
        self.assertEqual(called.call_count,1)
        self.assert_offline(r)
        for label in ("PRIVATE-ROUTE-ID extra","17.4,78.5","https://example.invalid/private"):
            with self.subTest(label=label):
                with closing(sqlite3.connect(self.index)) as c,c:
                    c.execute("UPDATE routes SET short_name=?",(label,))
                r=self.compare(p)
                self.assertEqual(r["status"],"ok",r)
                self.assertNotIn(label,json.dumps(r))
                self.assert_offline(r)

    def test_missing_or_changed_access_node_fails_before_any_plan(self):
        p=self.save();before=self.memory.read_bytes()
        with closing(sqlite3.connect(self.graph/"walk.sqlite3")) as c,c:
            c.execute("UPDATE nodes SET snap=0 WHERE lat=? AND lon=?",A)
        with patch.object(self.svc,"_multimodal",side_effect=AssertionError("must not plan")) as planner:
            result=self.compare(p)
            self.assertIn(result["status"],("unavailable","invalid_request","scope_changed"),result)
            planner.assert_not_called()
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline()
    def test_http_exact_path_origin_token_and_invalid_fields_before_planning(self):
        import http.client,threading
        from test_webserver import MetaParser
        from transitsense.webserver import make_server
        p=self.save();before=self.memory.read_bytes()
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
        payload={"name":p["name"],"revision":p["revision"],"depart_at":BASE.isoformat()}
        original=self.svc._multimodal
        with patch.object(self.svc,"_multimodal",wraps=original) as called:
            for method,path,h in (("POST","/api/departure-advisor",{"Content-Type":"application/json"}),
                                   ("POST","/api/departure-advisor",{**headers,"Origin":"https://other.invalid"}),
                                   ("POST","/api/departure-advisor",{**headers,"Host":"other.invalid"}),
                                   ("GET","/api/departure-advisor",headers),
                                   ("POST","/api/departure-advisor?live=true",headers)):
                status,_=req(method,path,payload,h)
                self.assertIn(status,(403,404,405));called.assert_not_called()
            status,body=req("POST","/api/departure-advisor",{**payload,"remember":True},headers)
            self.assertEqual(status,200);self.assertEqual(json.loads(body)["status"],"invalid_request");called.assert_not_called()
            status,body=req("POST","/api/departure-advisor",payload,headers)
            self.assertEqual(status,200);result=json.loads(body);self.assertEqual(result["status"],"ok",result)
            self.assertEqual(called.call_count,3)
        self.assertEqual(self.memory.read_bytes(),before);self.assert_offline(result)
