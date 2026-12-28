"""Deterministic automatic-watch acceptance using actual local HTTP.

Only synthetic indexes and controlled provider payloads are used.
There is no external network/model activity, background timer or measured
memory write. Each setup explicitly saves one fictional profile; those setup
writes are separately counted, not represented as evaluation writes.
"""
from contextlib import closing
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.request import Request, build_opener, ProxyHandler
from unittest.mock import patch

from scripts.evaluate_auto_decision import fixture, feeds, BASE, FIX_IDS
from scripts.ui_fixture import server_context
from transitsense import evidence
from transitsense.console import ConsoleService


class Fixture:
    def __init__(self,stack):
        self.root=Path(stack.enter_context(TemporaryDirectory()))/"fixture"
        fixture(self.root)
        self.seconds=0
        self.base=BASE-timedelta(minutes=5)
        self.calls=[]
        self.external=[]
        self.model=[]
        self.scenario="fresh"
        self.fixed=None
        self.old_entity=False
        self.mutate=False
        with closing(sqlite3.connect(self.root/"bus.sqlite3")) as c, c:
            self.version=c.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]
        def fetch(url):
            assert url in (evidence.POSITIONS,evidence.UPDATES)
            self.calls.append(url)
            if self.mutate:
                self.mutate=False
                (self.root/"bus.sqlite3-wal").touch()
            raw=deepcopy(self.fixed if self.fixed is not None else feeds(
                self.scenario,int(self.now().timestamp()),self.version))
            if self.old_entity and url==evidence.UPDATES:
                raw[url]["entity"][0]["tripUpdate"]["timestamp"]=int(self.now().timestamp())-89
            return raw[url]
        def no_model():
            self.model.append(True)
            raise AssertionError("Model prohibited")
        original=socket.socket.connect
        def local(sock,address):
            if not isinstance(address,tuple) or address[0]!="127.0.0.1":
                self.external.append(True)
                raise AssertionError("External connection prohibited")
            return original(sock,address)
        stack.enter_context(patch("socket.socket.connect",local))
        stack.enter_context(patch("transitsense.console.get_json",side_effect=fetch))
        stack.enter_context(patch("transitsense.console.time",SimpleNamespace(monotonic=lambda:self.seconds)))
        self.svc=ConsoleService(self.root,self.root/"memory.sqlite3",walk_dir=self.root/"walk",
                                clock=self.now,watch_clock=lambda:self.seconds,model_factory=no_model)
        self.origin=stack.enter_context(server_context(self.svc))
        self.opener = build_opener(ProxyHandler({}))
        page=self.opener.open(self.origin+"/",timeout=5)
        with page:markup=page.read().decode("utf-8")
        self.token=re.search(r'<meta\s+name="transitsense-token"\s+content="([^"]+)"',markup).group(1)
        profile=self.call("save-auto-commute",{
            "name":"PRIVATE-watch-fixture","origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1],
            "depart_time":"14:00","arrive_by":"18:00"})["profile"]
        self.profile={"name":profile["name"],"revision":profile["revision"]}
        self.before=self.digest()

    def now(self):
        return self.base+timedelta(seconds=self.seconds)

    def advance(self,seconds):
        self.seconds+=seconds

    def digest(self):
        return hashlib.sha256(self.svc.memory_db.read_bytes()).digest()

    def call(self,action,payload):
        request=Request(self.origin+"/api/"+action,data=json.dumps(payload).encode(),
                        headers={"Content-Type":"application/json","Origin":self.origin,
                                 "X-TransitSense-Token":self.token})
        with self.opener.open(request,timeout=10) as response:
            r=json.load(response)
        if action.startswith("auto-watch-"):
            packed=json.dumps(r)
            assert all(s not in packed for s in ("PRIVATE-","route_id","trip_id","origin_id",
                "destination_id","candidate_scope_key","recommendation_key","feed_sha256"))
        return r

    def start(self):
        result=self.call("auto-watch-start",self.profile|{"live":True})
        assert result["status"]=="active" and result["current"] is None
        assert not self.calls
        return {"session_id":result["session_id"]}

    def refresh(self,key):
        return self.call("auto-watch-refresh",key)

    def status(self,key):
        return self.call("auto-watch-status",key)

    def stop(self,key):
        return self.call("auto-watch-stop",key)


def run_case(name,f):
    key=f.start()
    if name=="baseline_disruption_unknown":
        baseline=f.refresh(key)
        assert baseline["current"]["disrupted_candidates"]==0
        assert baseline["changed"] and baseline["events"][-1]["kind"]=="baseline"
        f.advance(60);f.scenario="first_cancel"
        disruption=f.refresh(key)
        assert disruption["current"]["state"]=="alternative_recommended"
        assert disruption["current"]["disrupted_candidates"]==1 and disruption["changed"]
        f.advance(60);f.scenario="missing"
        unknown=f.refresh(key)
        assert unknown["current"]["state"]=="live_evidence_unknown"
        assert unknown["events"][-1]["kind"]=="disruption_no_longer_confirmed"
        assert unknown["current"]["disrupted_candidates"]==0 and len(f.calls)==6
        return {"ticks":3,"meaningful_events":3,"disruption_changes":1,"unknown_after_disruption":True}
    if name=="repeated_generation":
        f.fixed=feeds("first_cancel",int(f.now().timestamp()),f.version)
        first=f.refresh(key);assert first["current"]["state"]=="alternative_recommended"
        f.advance(60);second=f.refresh(key)
        assert second["current"]["state"]=="alternative_recommended" and second["changed"] is False
        assert len(second["events"])==1 and len(f.calls)==4
        return {"ticks":2,"meaningful_events":1,"duplicate_alerts":0}
    if name=="cooldown":
        first=f.refresh(key);assert first["next_poll_after_seconds"]==60
        for _ in range(3):assert f.refresh(key)["status"]=="cooldown"
        f.advance(59);assert f.refresh(key)["status"]=="cooldown"
        assert len(f.calls)==2
        f.advance(1);assert f.refresh(key)["status"]=="active" and len(f.calls)==4
        return {"ticks":2,"blocked_refreshes":4,"blocked_source_requests":0}
    if name=="stop_no_background":
        first=f.refresh(key);assert first["current"]
        assert f.stop(key)["status"]=="stopped"
        f.advance(120)
        assert f.status(key)["status"]=="inactive" and f.refresh(key)["status"]=="inactive"
        assert len(f.calls)==2
        return {"ticks":1,"post_stop_source_requests":0,"automatic_resume":False}
    if name=="entity_expiry":
        f.scenario="first_cancel";f.old_entity=True
        first=f.refresh(key);assert first["current"]["state"]=="alternative_recommended"
        assert first["current"]["valid_for_seconds"]<=2
        f.advance(2);later=f.status(key)
        assert later["current"] is None and len(f.calls)==2
        return {"ticks":1,"expired_current_cleared":True,"status_source_requests":0}
    if name=="scope_source_race":
        f.mutate=True
        first=f.refresh(key)
        assert first["status"] in ("inactive","scope_changed") and len(f.calls)==1
        (f.root/"bus.sqlite3-wal").unlink()
        assert f.refresh(key)["status"]=="inactive" and len(f.calls)==1
        return {"ticks":1,"scope_invalidated":True,"later_source_requests":0}
    if name=="revision_invalidated":
        from transitsense import auto_commutes
        original=auto_commutes.get
        def changed(db,profile):
            row=original(db,profile)
            return None if row is None else {**row,"revision":"f"*32}
        # Simulate changed saved revision at the trusted read boundary
        # without performing a write in the measured evaluation.
        with patch.object(auto_commutes,"get",side_effect=changed):
            result=f.refresh(key)
        assert result["status"]=="scope_changed" and not f.calls
        assert f.refresh(key)["status"]=="inactive"
        return {"ticks":0,"revision_invalidated":True,"post_revision_source_requests":0}
    if name=="clock_rollback":
        assert f.refresh(key)["current"]
        f.advance(-1)
        assert f.status(key)["status"]=="inactive" and len(f.calls)==2
        return {"ticks":1,"scope_invalidated":True,"rollback_source_requests":0}
    if name=="departure_expiry":
        f.advance(300)
        assert f.refresh(key)["status"]=="inactive" and not f.calls
        return {"ticks":0,"departure_expired":True,"late_source_requests":0}
    if name=="idle_expiry":
        f.advance(150)
        assert f.refresh(key)["status"]=="inactive" and not f.calls
        return {"ticks":0,"idle_expired":True,"hidden_source_requests":0}
    raise AssertionError("Unknown case")


CASES=("baseline_disruption_unknown","repeated_generation","cooldown","stop_no_background",
       "entity_expiry","scope_source_race","revision_invalidated","clock_rollback","departure_expiry","idle_expiry")


def run():
    results=[]
    totals={"external_provider_requests":0,"model_calls":0,"memory_writes":0,"fixture_source_requests":0}
    for name in CASES:
        with ExitStack() as stack:
            f=Fixture(stack)
            result=run_case(name,f)
            assert f.digest()==f.before and not f.external and not f.model
            count=len(f.calls)
            results.append({"scenario":name,"fixture_source_requests":count,**result})
            totals["fixture_source_requests"]+=count
    return {"scope":"Controlled automatic exact-stop foreground watch with synthetic provider fixtures; no actual service, background or physical device claim.",
            "metrics":{"controlled_cases":len(CASES),"mismatches":0,"setup_profile_writes":len(CASES),**totals},
            "results":results}


if __name__=="__main__":
    print(json.dumps(run(),sort_keys=True,indent=2,ensure_ascii=True,allow_nan=False))
