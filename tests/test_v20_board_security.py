"""Independent v2.0 local HTTP and live stop-board safety, synthetic feeds only."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch

from transitsense.console import ConsoleService
from transitsense.evidence import POSITIONS,UPDATES
from transitsense.gtfs import SCHEMA,INDEXES

IST=timezone(timedelta(hours=5,minutes=30))
START=datetime(2026,12,25,12,0,tzinfo=IST)
EPOCH=int(START.timestamp())
VERSION="fixture-v20"
STOP="PRIVATE-BOARD-STOP";MID="PRIVATE-MIDDLE";FINAL="PRIVATE-FINAL";OTHER="PRIVATE-OTHER-SAME-NAME"
ROUTE="PRIVATE-ROUTE"; LOOP="PRIVATE-LOOP"; T1="PRIVATE-TRIP-1"; T2="PRIVATE-TRIP-2";T3="PRIVATE-TRIP-3";FREQ="PRIVATE-FREQ"
def sec(minute):return 12*3600+minute*60
def descriptor(t,start,**extra):
    return {"tripId":t,"routeId":ROUTE,"startDate":"20261225","startTime":f"12:{start:02}:00","directionId":0,**extra}
def position(t,start,**extra):
    return {"id":"private-entity-"+t,"vehicle":{"vehicle":{"id":"private-bus-"+t},
            "position":{"latitude":17.412345,"longitude":78.512345},"timestamp":EPOCH-5,
            "trip":descriptor(t,start,**extra)}}
def update(t,start,rows=(),**extra):
    return {"id":"private-update-"+t,"tripUpdate":{"vehicle":{"id":"private-bus-"+t},
            "timestamp":EPOCH-5,"trip":descriptor(t,start,**extra),"stopTimeUpdate":list(rows),
            "providerMessage":"private provider free text"}}
def feed(rows,version=VERSION,stamp=EPOCH-5):
    return {"header":{"timestamp":stamp,"feedVersion":version,"incrementality":"FULL_DATASET"},"entity":list(rows)}

class BoardSecurityTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.db=self.root/"bus.sqlite3";self.memory=self.root/"memory.sqlite3"
        with closing(sqlite3.connect(self.db)) as c,c:
            c.executescript(SCHEMA);c.executescript(INDEXES)
            c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version",VERSION),("sha256","a"*64),("source","fixture")])
            c.executemany("INSERT INTO stops VALUES (?,?,?,?,?,?)",[
                (STOP,"Selected public stop",17.4,78.5,None,0),(MID,"Fixture middle",17.41,78.5,None,0),
                (FINAL,"Fixture final",17.42,78.5,None,0),(OTHER,"Selected public stop",17.4,78.5,None,0),
                ("PRIVATE-PARENT","Fixture station",17.4,78.5,None,1)])
            c.execute("INSERT INTO routes VALUES (?,?,?)",(ROUTE,"280","Public fixture route"))
            c.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
            for t,items in [(LOOP,[(STOP,4),(MID,6),(STOP,8),(FINAL,40)]),
                            (T1,[(STOP,10),(FINAL,40)]),(T2,[(STOP,12),(FINAL,40)]),
                            (T3,[(STOP,14),(FINAL,40)]),(FREQ,[(STOP,2),(FINAL,40)]),
                            ("PRIVATE-OTHER-TRIP",[(OTHER,1),(FINAL,30)])]:
                c.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(t,ROUTE,"S","Public fixture destination",0))
                c.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                    [(t,i,s,sec(m),sec(m),1,0,0) for i,(s,m) in enumerate(items,1)])
            # A genuine exact frequency departure appears before the four
            # ordinary dated rows, but it never receives live proof.
            c.execute("INSERT INTO frequencies VALUES (?,?,?,?,?)",(FREQ,sec(2),sec(3),60,1))
        self.now=START
        self.data={POSITIONS:feed([position(LOOP,4),position(T1,10),position(T2,12),position(T3,14)]),
                   UPDATES:feed([update(LOOP,4,[{"stopId":STOP,"stopSequence":1,"scheduleRelationship":"SKIPPED"},
                                           {"stopId":STOP,"stopSequence":3,"departure":{"time":EPOCH+500}}]),
                                 update(T1,10,scheduleRelationship="CANCELED"),
                                 update(T2,12,[{"stopId":STOP,"stopSequence":1,"departure":{"time":EPOCH+740}},
                                           {"stopId":FINAL,"stopSequence":2,"scheduleRelationship":"SKIPPED"}]),
                                 update(T3,14,[{"stopId":STOP,"stopSequence":1,"departure":{"time":EPOCH+850}}])])}
        self.calls=[];self.model=Mock(side_effect=AssertionError("No model authorized"))
        self.svc=ConsoleService(self.root,self.memory,clock=lambda:self.now,model_factory=self.model)
        def fetch(url):
            self.calls.append(url)
            self.assertIn(url,(POSITIONS,UPDATES))
            return deepcopy(self.data[url])
        self.provider=self.enterContext(patch("transitsense.console.get_json",side_effect=fetch))
        self.remote=self.enterContext(patch("transitsense.live.get_json",side_effect=AssertionError("No external network")))
    def board(self,**extra):
        return self.svc.dispatch("stop-board",{"stop_id":STOP,**extra})
    def by_minute(self,result):
        return {datetime.fromisoformat(r["departure"]).minute:r for r in result["departures"] if r["departure"]}
    def assert_private_absent(self,r):
        serialized=json.dumps(r)
        for value in ("PRIVATE-","private-entity","private-bus","private-update","private provider free text",
                      "17.412345","78.512345","trip_id","tripId","route_id","stop_id","vehicle_id","latitude","longitude",
                      "source_details","board_prediction","alight_prediction"):
            self.assertNotIn(value,serialized)
        self.assertFalse(self.memory.exists());self.model.assert_not_called();self.remote.assert_not_called()
    def assert_live_status(self,row,status,estimate=None):
        l=row["live_evidence"];self.assertEqual(l["status"],status,l)
        self.assertLessEqual(set(l),{"status","note","checked_at","departure_estimate"})
        if estimate is None:self.assertNotIn("departure_estimate",l)
        else:self.assertEqual(l["departure_estimate"],estimate)
    def test_default_static_and_invalid_live_requests_never_fetch(self):
        static=self.board()
        self.assertEqual(static["status"],"ok")
        self.assertEqual(static["live_status"],"not_evaluated")
        self.assertTrue(all("live_evidence" not in row for row in static["departures"]))
        self.assertEqual(static,self.board(live=False))
        for fields in ({"live":True,"depart_at":START.isoformat()},{"live":True,"depart_at":None},
                       {"live":True,"depart_at":""},{"live":1},{"live":"true"},{"live":None},
                       {"live":True,"route_id":ROUTE},{"live":True,"remember":True},
                       {"live":True,"provider_url":"https://example.invalid"},
                       {"live":True,"stop_id":"unknown"},{"live":True,"stop_id":"PRIVATE-PARENT"}):
            with self.subTest(fields=fields):
                r=self.board(**fields);self.assertEqual(r["status"],"invalid_request",r)
        self.assertEqual(self.calls,[]);self.assert_private_absent(static)

    def test_exact_occurrence_cancellation_frequency_and_bounded_cache(self):
        static=self.board()
        live=self.board(live=True)
        self.assertEqual(live["status"],"ok",live)
        self.assertEqual(live["live_checked_count"],4)
        self.assertEqual(live["live_check_limit"],4)
        self.assertEqual(len(live["departures"]),len(static["departures"]))
        self.assertEqual([{k:v for k,v in r.items() if k!="live_evidence"} for r in live["departures"]],static["departures"])
        by=self.by_minute(live)
        self.assert_live_status(by[2],"unsupported_frequency")
        self.assert_live_status(by[4],"provider_board_stop_skipped_reported")
        self.assert_live_status(by[8],"provider_departure_estimate",EPOCH+500)
        self.assert_live_status(by[10],"provider_cancellation_reported")
        self.assert_live_status(by[12],"unknown") # only final stop skipped, not boarding
        self.assert_live_status(by[14],"not_checked")
        self.assertEqual(self.calls,[POSITIONS,UPDATES])
        # Recheck while the shared short cache is still fresh: no extra fetch.
        again=self.board(live=True);self.assertEqual(again,live)
        self.assertEqual(self.calls,[POSITIONS,UPDATES])
        self.assert_private_absent(live)

    def test_route_coincidence_wrong_date_and_ambiguous_repeated_occurrence_stay_unknown(self):
        self.data[POSITIONS]=feed([position(LOOP,4,startDate="20261224"),
                                   position(T1,10,startDate="20261224"),position(T2,12)])
        self.data[UPDATES]=feed([
            update(LOOP,4,[{"stopId":STOP,"departure":{"time":EPOCH+300}}]),
            update(T1,10,scheduleRelationship="CANCELED",startDate="20261224"),
            update(T2,12,[{"stopId":OTHER,"stopSequence":1,"departure":{"time":EPOCH+740}}])
        ])
        r=self.board(live=True);self.assertEqual(r["status"],"ok",r)
        by=self.by_minute(r)
        for m in (4,8,10,12):
            self.assert_live_status(by[m],"unknown")
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)

    def test_source_version_or_staleness_never_promotes_claims(self):
        self.data[UPDATES]["header"]["feedVersion"]="mismatched"
        r=self.board(live=True)
        by=self.by_minute(r)
        for m in (4,8,10,12):self.assert_live_status(by[m],"unknown")
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)
        self.svc._source_cache.clear()
        self.data[UPDATES]["header"]["feedVersion"]=VERSION
        self.data[POSITIONS]["header"]["timestamp"]=EPOCH-91
        r=self.board(live=True)
        by=self.by_minute(r)
        for m in (4,8,10,12):self.assert_live_status(by[m],"unknown")
        self.assertEqual(self.calls,[POSITIONS,UPDATES,POSITIONS,UPDATES]);self.assert_private_absent(r)

    def test_completion_clock_cannot_show_expired_provider_estimates(self):
        def slow(url):
            self.calls.append(url)
            if url==UPDATES:self.now=START+timedelta(seconds=120)
            return deepcopy(self.data[url])
        self.provider.side_effect=slow
        r=self.board(live=True)
        by=self.by_minute(r)
        for m in (4,8,10,12):self.assert_live_status(by[m],"unknown")
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)

    def test_exact_dated_cancel_can_be_adverse_without_vehicle_but_empty_board_no_fetch(self):
        empty=self.board(stop_id=FINAL,live=True)
        self.assertEqual(empty["status"],"no_departures",empty);self.assertEqual(self.calls,[])
        self.data[POSITIONS]=feed([])
        r=self.board(live=True);by=self.by_minute(r)
        self.assert_live_status(by[10],"provider_cancellation_reported")
        for m in (4,8,12):self.assert_live_status(by[m],"unknown")
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)

    def test_completed_cached_request_loses_all_claims_if_clock_ages_during_last_check(self):
        engine=self.svc._new_live()
        underlying=engine.check;attempts=[]
        def check(*args,**kw):
            result=underlying(*args,**kw);attempts.append(result)
            if len(attempts)==4:self.now=START+timedelta(seconds=120)
            return result
        with patch.object(engine,"check",side_effect=check),patch.object(self.svc,"_new_live",return_value=engine):
            r=self.board(live=True)
        self.assertEqual(len(attempts),4)
        self.assertEqual(self.calls,[POSITIONS,UPDATES])
        self.assertNotIn("live_source_timestamps",r)
        by=self.by_minute(r)
        for m in (4,8,10,12):self.assert_live_status(by[m],"unknown")
        self.assert_private_absent(r)

    def test_injected_future_checked_clock_cannot_preserve_earlier_claims(self):
        engine=self.svc._new_live()
        underlying=engine.check
        def check(*args,**kw):
            result=deepcopy(underlying(*args,**kw))
            result["checked_at"]+=10
            for source in result["source_details"].values():source["age_seconds"]+=10
            result["provider_raw_payload"]="private provider free text"
            return result
        with patch.object(engine,"check",side_effect=check),patch.object(self.svc,"_new_live",return_value=engine):
            r=self.board(live=True)
        self.assertNotIn("live_source_timestamps",r)
        by=self.by_minute(r)
        for m in (4,8,10,12):
            self.assert_live_status(by[m],"unknown")
            self.assertNotIn("checked_at",by[m]["live_evidence"])
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)

    def test_http_token_origin_and_explicit_live_only(self):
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
        parser=MetaParser();parser.feed(body.decode())
        headers={"Origin":origin,"Content-Type":"application/json","X-TransitSense-Token":parser.token}
        payload={"stop_id":STOP,"live":True}
        for method,path,h in (("POST","/api/stop-board",{"Content-Type":"application/json"}),
                              ("POST","/api/stop-board",{**headers,"Origin":"https://other.invalid"}),
                              ("POST","/api/stop-board",{**headers,"Host":"other.invalid"}),
                              ("GET","/api/stop-board",headers),
                              ("POST","/api/stop-board?live=true",headers)):
            status,_=req(method,path,payload,h)
            self.assertIn(status,(403,404,405));self.assertEqual(self.calls,[])
        status,body=req("POST","/api/stop-board",{**payload,"depart_at":START.isoformat()},headers)
        self.assertEqual(status,200);self.assertEqual(json.loads(body)["status"],"invalid_request")
        self.assertEqual(self.calls,[])
        status,body=req("POST","/api/stop-board",payload,headers)
        self.assertEqual(status,200);r=json.loads(body);self.assertEqual(r["status"],"ok",r)
        self.assertEqual(self.calls,[POSITIONS,UPDATES]);self.assert_private_absent(r)
