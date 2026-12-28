"""Independent v4 automatic transit decision API security; entirely local fixtures."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timedelta
from unittest.mock import patch,Mock
import json,sqlite3,unittest
import test_v23_security as fixture
from transitsense.console import ConsoleService
from transitsense.evidence import POSITIONS,UPDATES

START,DEST=fixture.START,fixture.DEST
ALIGHT,BOARD=fixture.ALIGHT,fixture.BOARD
BASE=fixture.BASE; EPOCH=int(BASE.timestamp()); VERSION="fixture-v23"
ACTION="auto-bus-decision"

class AutoDecisionSecurity(unittest.TestCase):
    def setUp(self):
        fixture.WalkTransferSecurity.setUp(self)
        self.now=BASE;self.svc.clock=lambda:self.now
        self.calls=[]
        self.live.side_effect=ConsoleService._new_live.__get__(self.svc,ConsoleService)
        self.write("INSERT INTO trips VALUES ('DIRECT','PRIVATE-ROUTE-1','SERVICE','Fixture destination',0)")
        self.write("INSERT INTO stop_times VALUES ('DIRECT',1,?,29100,29100,1,0,0)",(START,))
        self.write("INSERT INTO stop_times VALUES ('DIRECT',2,?,32400,32400,1,0,0)",(DEST,))
        self.data={POSITIONS:self.feed([self.position("PRIVATE-TRIP-1"),self.position("PRIVATE-TRIP-2"),self.position("DIRECT")]),
                   UPDATES:self.feed([self.update("PRIVATE-TRIP-1"),self.update("PRIVATE-TRIP-2"),self.update("DIRECT")])}
        def fetch(url):
            self.calls.append(url);self.assertIn(url,(POSITIONS,UPDATES))
            return deepcopy(self.data[url])
        self.provider.side_effect=fetch
        self.remote=self.enterContext(patch("transitsense.live.get_json",side_effect=AssertionError("No external network")))
    write=fixture.WalkTransferSecurity.write
    def desc(self,trip,**fields):
        return {"tripId":trip,"routeId":"PRIVATE-ROUTE-2" if trip=="PRIVATE-TRIP-2" else "PRIVATE-ROUTE-1",
                "startDate":"20261225","startTime":"08:30:00" if trip=="PRIVATE-TRIP-2" else "08:05:00",
                "directionId":0,**fields}
    def position(self,trip,**fields):
        return {"id":"raw-private-entity-"+trip,"vehicle":{"vehicle":{"id":"raw-private-bus-"+trip},
             "position":{"latitude":17.412345,"longitude":78.512345},"timestamp":EPOCH-5,"trip":self.desc(trip,**fields)}}
    def update(self,trip,rows=(),**fields):
        return {"id":"raw-private-update-"+trip,"tripUpdate":{"vehicle":{"id":"raw-private-bus-"+trip},
                "timestamp":EPOCH-5,"trip":self.desc(trip,**fields),"stopTimeUpdate":list(rows),"providerMessage":"raw private provider text"}}
    def feed(self,rows,stamp=EPOCH-5,version=VERSION):
        return {"header":{"timestamp":stamp,"feedVersion":version,"incrementality":"FULL_DATASET"},"entity":rows}
    def payload(self,**kw):
        return {"origin_id":START,"destination_id":DEST,"depart_at":BASE.isoformat(),"arrive_by":"2026-12-25T09:05:00+05:30","live":False,**kw}
    def ask(self,**kw):return self.svc.dispatch(ACTION,self.payload(**kw))
    def private(self,r=None,*,memory_unchanged=True):
        self.model.assert_not_called();self.remote.assert_not_called()
        if memory_unchanged:self.assertEqual(self.memory.read_bytes() if self.memory.exists() else None,self.baseline)
        if r is not None:
            s=json.dumps(r)
            for raw in ("raw-private-entity","raw-private-bus","raw-private-update","raw private provider text","17.412345","78.512345","vehicle_id","tripUpdate","providerMessage","stopTimeUpdate","latitude","longitude"):
                self.assertNotIn(raw,s)
    def test_schedule_only_and_no_supported_options_never_fetch(self):
        r=self.ask();self.assertEqual(r["status"],"ok",r)
        self.assertTrue(r["journeys"]);self.assertEqual(self.calls,[]);self.live.assert_not_called()
        self.private(r)
        # If dates have no service, an explicit live request within current
        # window must not fetch merely to invent a route.
        self.write("INSERT INTO calendar_dates VALUES ('SERVICE','20261225',2)")
        r=self.ask(live=True);self.assertFalse(r.get("journeys"),r)
        self.assertEqual(self.calls,[]);self.private(r)
    def test_scope_fields_and_live_window_fail_before_network(self):
        fields=({"live":1},{"live":"true"},{"live":None},{"origin_id":DEST},
                {"origin_id":True},{"destination_id":"not indexed"},{"origin_id":fixture.PA},
                {"depart_at":"08:00"},{"depart_at":None},{"live":True,"depart_at":"2026-12-24T08:00:00+05:30"},
                {"live":True,"depart_at":"2026-12-26T08:00:00+05:30"},
                {"live":True,"depart_at":"2026-12-25T07:58:59+05:30"},
                {"live":True,"depart_at":"2026-12-25T10:00:01+05:30","arrive_by":"2026-12-25T11:00:00+05:30"},
                {"remember":True},{"provider_url":"https://example.invalid"},{"model":"x"},{"revision":"x"},
                {"transfer_from_id":ALIGHT},{"network":"bus_only"},{"origin":fixture.point(fixture.S)},{"arrive_by":"07:59"})
        for extra in fields:
            with self.subTest(extra=extra):
                r=self.ask(**extra);self.assertEqual(r["status"],"invalid_request",r)
        missing=self.payload();del missing["live"]
        self.assertEqual(self.svc.dispatch(ACTION,missing)["status"],"invalid_request")
        self.assertEqual(self.calls,[]);self.live.assert_not_called();self.private()
    def test_live_fixed_cache_singleton_checks_no_raw_provider_payload(self):
        # Community provider evidence for three unique exact scheduled legs.
        from transitsense.evidence import LiveEvidence
        orig=LiveEvidence.check
        seen=[]
        def checked(engine,mode,itinerary,conn):
            seen.append(itinerary);self.assertEqual(mode,"bus");self.assertEqual(len(itinerary["legs"]),1)
            return orig(engine,mode,itinerary,conn)
        with patch.object(LiveEvidence,"check",autospec=True,side_effect=checked):
            r=self.ask(live=True)
            again=self.ask(live=True)
        self.assertEqual(r["status"],"ok",r);self.assertTrue(seen);self.assertLessEqual(len(seen),12)
        self.assertEqual(self.calls,[POSITIONS,UPDATES])
        self.private(r);self.private(again)
    def decision_rows(self,r):
        self.assertEqual(r["status"],"ok",r)
        return r["decision"]["candidate_assessments"]
    def test_fresh_exact_cancellation_can_remove_candidate_not_verify_transfer(self):
        self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED"),
                                     self.update("PRIVATE-TRIP-2"),self.update("DIRECT")])
        r=self.ask(live=True);assess=self.decision_rows(r)
        wi=next(i for i,j in enumerate(r["journeys"]) if j["transfers"]==1)
        di=next(i for i,j in enumerate(r["journeys"]) if j["transfers"]==0)
        by={a["index"]:a for a in assess}
        self.assertTrue(by[wi]["disrupted"],r);self.assertFalse(by[di]["disrupted"],r)
        self.assertEqual(r["decision"]["recommended_index"],di,r)
        self.assertIn("provider_cancellation_reported",[x["status"] for x in by[wi]["leg_evidence"]])
        self.assertFalse(any(x.get("live_transfer_verified") is True for x in assess))
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.private(r)
    def test_wrong_date_version_and_stale_pair_never_promote_adverse(self):
        for variant in ("wrong_date","wrong_version","stale"):
            with self.subTest(variant=variant):
                self.svc._source_cache.clear()
                stale=EPOCH-91 if variant=="stale" else EPOCH-5
                ver="wrong" if variant=="wrong_version" else VERSION
                descriptor={"startDate":"20261224"} if variant=="wrong_date" else {}
                self.data[POSITIONS]=self.feed([self.position("PRIVATE-TRIP-1",**descriptor)],stamp=stale)
                self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED",**descriptor)],stamp=stale,version=ver)
                r=self.ask(live=True);assess=self.decision_rows(r)
                self.assertFalse(any(a["disrupted"] for a in assess),r)
                self.assertFalse(any(x["status"]=="provider_cancellation_reported" for a in assess for x in a["leg_evidence"]),r)
                self.private(r)
        self.assertEqual(self.calls,[POSITIONS,UPDATES]*3)
    def test_forged_adapter_route_scope_cannot_promote_cancellation(self):
        from transitsense.evidence import LiveEvidence
        self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED")])
        original=LiveEvidence.check
        def forged(engine,mode,itinerary,conn):
            result=original(engine,mode,itinerary,conn)
            for leg in result.get("legs",[]):
                if leg.get("status")=="provider_cancellation_reported":leg["route_id"]="FORGED-UNRELATED-ROUTE"
            return result
        with patch.object(LiveEvidence,"check",autospec=True,side_effect=forged):
            r=self.ask(live=True)
        assess=self.decision_rows(r)
        self.assertFalse(any(a["disrupted"] for a in assess),r)
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.private(r)

    def test_malformed_or_wrong_scope_static_planner_cannot_fetch(self):
        from transitsense import auto_walking_transfer as auto
        original=auto.plan
        for variant in ("wrong_feed","wrong_leg_endpoint","wrong_timing"):
            def malformed(conn,*args,**kwargs):
                result=original(conn,*args,**kwargs)
                if variant=="wrong_feed":
                    result["evidence"]["sha256"]="b"*64
                    for j in result["journeys"]:j["evidence"]["sha256"]="b"*64
                elif variant=="wrong_leg_endpoint":
                    # All candidate starts agree with each other, but not the
                    # exact requested start or indexed occurrence.
                    for j in result["journeys"]:j["legs"][0]["from_stop_id"]="FORGED_UNRELATED_STOP"
                else:
                    result["journeys"][0]["legs"][0]["timing_basis"]="frequency_estimated"
                return result
            self.calls.clear();self.svc._source_cache.clear();self.live.reset_mock()
            with self.subTest(variant=variant),patch("transitsense.auto_walking_transfer.plan",side_effect=malformed):
                r=self.ask(live=True)
                self.assertEqual(self.calls,[],r)
                self.assertTrue(r.get("recommended_index") is None)
                self.assertFalse(r.get("journeys"),r);self.live.assert_not_called()
                self.private(r)

    def test_completion_clock_ages_source_after_first_fetch(self):
        self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED")])
        def slow(url):
            self.calls.append(url)
            if url==UPDATES:self.now=BASE+timedelta(seconds=120)
            return deepcopy(self.data[url])
        self.provider.side_effect=slow
        # Keep the live departure window valid even as the source ages.
        r=self.ask(live=True,depart_at=(BASE+timedelta(minutes=2)).isoformat());assess=self.decision_rows(r)
        self.assertFalse(any(a["disrupted"] for a in assess),r)
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.private(r)

    def test_changed_local_source_during_live_invalidates_result_and_no_write(self):
        self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED")])
        def mutate(url):
            self.calls.append(url)
            if url==UPDATES:self.write("UPDATE metadata SET value=? WHERE key='sha256'",("b"*64,))
            return deepcopy(self.data[url])
        self.provider.side_effect=mutate
        r=self.ask(live=True)
        self.assertNotEqual(r["status"],"ok",r)
        self.assertFalse(r.get("journeys"),r)
        self.assertEqual(self.calls,[POSITIONS,UPDATES])
        self.private(r)

    def test_http_exact_origin_token_host_method_and_invalid_live_fields(self):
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
        for method,target,h in (("POST",path,{"Content-Type":"application/json"}),("POST",path,{**headers,"Origin":"https://other.invalid"}),
                               ("POST",path,{**headers,"Host":"other.invalid"}),("GET",path,headers),("POST",path+"?live=true",headers)):
            status,_=req(method,target,self.payload(live=True),h);self.assertIn(status,(403,404,405));self.assertEqual(self.calls,[])
        status,body=req("POST",path,self.payload(live=True,remember=True),headers)
        self.assertEqual(status,200);self.assertEqual(json.loads(body)["status"],"invalid_request");self.assertEqual(self.calls,[])
        status,body=req("POST",path,self.payload(live=False),headers);r=json.loads(body)
        self.assertEqual(status,200);self.assertEqual(r["status"],"ok",r);self.assertEqual(self.calls,[])
        self.private(r)
    def save(self,**extra):
        return self.svc.dispatch("save-auto-commute",{"name":"fixture-auto","origin_id":START,"destination_id":DEST,
                                 "depart_time":"08:00","arrive_by":"09:05",**extra})
    def get_profile(self,**extra):
        r=self.save(**extra);self.assertEqual(r["status"],"ok",r)
        return r.get("commute",r.get("profile"))
    def check_saved(self,p,**extra):
        return self.svc.dispatch("check-auto-commute",{"name":p["name"],"revision":p["revision"],"depart_at":BASE.isoformat(),
                                 "live":False,"remember":False,**extra})
    def history_saved(self,p):
        return self.svc.dispatch("auto-commute-history",{"name":p["name"],"revision":p["revision"]})
    def test_saved_profile_revisions_readonly_and_explicit_history_guards(self):
        p=self.get_profile()
        self.assertRegex(p["revision"],r"^[0-9a-f]{32}$")
        self.assertEqual((p["origin_id"],p["destination_id"]),(START,DEST))
        before=self.memory.read_bytes()
        listed=self.svc.dispatch("list-auto-commutes",{});self.assertEqual(listed["status"],"ok",listed)
        self.assertEqual(self.memory.read_bytes(),before)
        checked=self.check_saved(p);self.assertEqual(checked["status"],"ok",checked)
        self.assertEqual(self.memory.read_bytes(),before)
        history=self.history_saved(p);self.assertEqual(history["status"],"ok",history)
        self.assertFalse(history.get("history",history.get("observations",[])))
        changed=self.get_profile(expected_revision=p["revision"],arrive_by="09:10")
        self.assertNotEqual(changed["revision"],p["revision"])
        modified=self.memory.read_bytes()
        for action,body in (("check-auto-commute",{"name":p["name"],"revision":p["revision"],"live":True,"remember":True}),
                            ("auto-commute-history",{"name":p["name"],"revision":p["revision"]}),
                            ("forget-auto-commute",{"name":p["name"],"revision":p["revision"]})):
            r=self.svc.dispatch(action,body);self.assertNotEqual(r["status"],"ok",r)
        self.assertEqual(self.memory.read_bytes(),modified);self.assertEqual(self.calls,[])
        self.private(checked,memory_unchanged=False)
    def test_saved_invalid_fields_and_missing_revision_cannot_write_or_fetch(self):
        empty=self.svc.dispatch("list-auto-commutes",{});self.assertEqual(empty["status"],"ok",empty);self.assertFalse(self.memory.exists())
        for extra in ({"origin_id":True},{"destination_id":START},{"origin_id":"unknown"},{"origin_id":fixture.PA},
                      {"name":""},{"depart_time":"8:00"},{"arrive_by":"bad"},{"live":True},{"remember":True},
                      {"origin":fixture.point(fixture.S)},{"provider_url":"https://example.invalid"}):
            with self.subTest(extra=extra):
                r=self.save(**extra);self.assertEqual(r["status"],"invalid_request",r);self.assertFalse(self.memory.exists())
        p=self.get_profile();before=self.memory.read_bytes()
        for action,body in (("check-auto-commute",{"name":p["name"],"remember":True,"live":True}),
                           ("forget-auto-commute",{"name":p["name"]}),
                           ("auto-commute-history",{"name":p["name"]}),
                           ("check-auto-commute",{"name":p["name"],"revision":p["revision"],"live":True,"origin_id":DEST}),
                           ("check-auto-commute",{"name":p["name"],"revision":p["revision"],"live":True,"depart_at":"2026-12-24T08:00:00+05:30"}),
                           ("check-auto-commute",{"name":p["name"],"revision":p["revision"],"remember":"true"}),
                           ("list-auto-commutes",{"remember":True})):
            with self.subTest(action=action,body=body):
                r=self.svc.dispatch(action,body);self.assertEqual(r["status"],"invalid_request",r)
        self.assertEqual(self.memory.read_bytes(),before);self.assertEqual(self.calls,[])
        self.private(memory_unchanged=False)
    def test_explicit_remember_persists_only_derived_summary_and_revision_change_clears(self):
        p=self.get_profile()
        result=self.check_saved(p,remember=True)
        self.assertEqual(result["status"],"ok",result)
        h=self.history_saved(p);self.assertEqual(h["status"],"ok",h)
        rows=h.get("history",h.get("observations",[]))
        self.assertEqual(len(rows),1,h)
        serialized=json.dumps(rows)
        for raw in ("PRIVATE-TRIP-","PRIVATE-ROUTE-","FIXTURE_START","FIXTURE_DEST","raw-private",
                    "geometry","proof_path","trip_id","route_id","stop_id","vehicle_id","providerMessage",
                    "17.412345","78.512345"):
            self.assertNotIn(raw,serialized)
        before=self.memory.read_bytes()
        self.check_saved(p,remember=False)
        self.assertEqual(self.memory.read_bytes(),before)
        p2=self.get_profile(expected_revision=p["revision"],arrive_by="09:15")
        h=self.history_saved(p2);self.assertFalse(h.get("history",h.get("observations",[])),h)
        self.assertEqual(self.calls,[])
        r=self.svc.dispatch("forget-auto-commute",{"name":p2["name"],"revision":p2["revision"]})
        self.assertEqual(r["status"],"ok",r)
        self.private(memory_unchanged=False)
    def test_stale_revision_during_live_check_cannot_store_new_history(self):
        from transitsense import auto_commutes
        p=self.get_profile()
        self.data[UPDATES]=self.feed([self.update("PRIVATE-TRIP-1",scheduleRelationship="CANCELED")])
        changed=[]
        def concurrent_edit(url):
            self.calls.append(url)
            if url==UPDATES:
                changed.append(auto_commutes.save(self.memory,p["name"],START,DEST,"08:00","09:15",
                                                expected_revision=p["revision"]))
            return deepcopy(self.data[url])
        self.provider.side_effect=concurrent_edit
        r=self.check_saved(p,live=True,remember=True)
        self.assertEqual(r["status"],"invalid_request",r)
        self.assertEqual(len(changed),1);self.assertNotEqual(changed[0]["revision"],p["revision"])
        h=self.history_saved(changed[0]);self.assertEqual(h["history"],[],h)
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.private(r,memory_unchanged=False)
