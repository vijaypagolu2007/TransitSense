"""Deterministic saved automatic departure comparison controls.

Real local schedule/graph fixture and ConsoleService dispatch. Deliberately
injected failed, partial, budget and revision-change controls are separate
from actual fixture schedule results. No provider/model requests or memory
writes during comparison; the temporary fixture's profiles are seeded first.
"""
from contextlib import ExitStack
from datetime import timedelta, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import os
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts'),str(ROOT/'tests')]
from evaluate_auto_decision import fixture,FIX_IDS,BASE
from transitsense import auto_commutes,auto_departure_advisor
from transitsense.console import ConsoleService


def run():
    records=[];prohibited=[]
    def deny(*args,**kwargs):
        prohibited.append(True)
        raise AssertionError("No external provider/model requests allowed")
    with TemporaryDirectory(prefix="auto-advisor-control-") as folder:
        root=Path(folder)/"source";fixture(root)
        svc=ConsoleService(root,root/"memory.sqlite3",walk_dir=root/"walk",
                           clock=lambda:BASE-timedelta(minutes=5),model_factory=deny,live_factory=deny)
        setup=(("ordinary","14:00","18:00"),("zero","14:00","14:40"),
               ("late","14:00","14:35"),("after_deadline","14:00","14:14"),
               ("overnight","23:50","00:10"),("without_deadline","14:00",None))
        profiles={}
        for label,depart,deadline in setup:
            payload={"name":"fixture "+label,"origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1],"depart_time":depart}
            if deadline is not None:payload["arrive_by"]=deadline
            saved=svc.dispatch("save-auto-commute",payload)
            assert saved["status"]=="ok"
            profiles[label]=saved["profile"]
        before=sha256(svc.memory_db.read_bytes()).hexdigest()
        original=svc._auto_decision_check
        def call(label,*,wrapper=None,base=BASE,expected=None,margins=None,latest=None,
                 expected_status="ok",calls=3,control="actual_fixture"):
            profile=profiles[label]
            payload={"name":profile["name"],"revision":profile["revision"],"depart_at":base.isoformat()}
            # Independently reconstruct the saved clock deadline, including
            # midnight rollover from the *preferred* saved departure, once.
            due=None
            if profile["arrive_by"]:
                h,m=map(int,profile["arrive_by"].split(":"))
                due=base.replace(hour=h,minute=m,second=0,microsecond=0)
                if profile["arrive_by"]<profile["depart_time"]:due+=timedelta(days=1)
            with patch.object(svc,"_auto_decision_check",side_effect=wrapper or original) as planner:
                result=svc.dispatch("auto-departure-advisor",payload)
                assert result["status"]==expected_status,(label,result["status"])
                assert planner.call_count==calls,(label,planner.call_count,calls)
                for invocation in planner.call_args_list:
                    req,live=invocation.args
                    assert req["arrive_by"]==due.isoformat() and live is False
            slots=result.get("slots",[])
            if expected_status=="ok":
                assert result["live_requested"] is False
                assert result["arrive_by"]==due.isoformat()
                assert len(slots)==3 and [x["offset_minutes"] for x in slots]==[0,15,30]
                assert [x["status"] for x in slots]==expected,(label,slots)
                assert result["latest_sampled_fit_index"]==latest,(label,result)
                assert [x.get("buffer_seconds") for x in slots]==(margins or [None]*3)
                for i,row in enumerate(slots):
                    stamp=base+timedelta(minutes=15*i)
                    assert row["depart_at"]==stamp.isoformat()
                    if "arrival_latest" in row:
                        arrival=datetime.fromisoformat(row["arrival_latest"])
                        assert arrival>=stamp and int((due-arrival).total_seconds())==row["buffer_seconds"]
                        assert (row["status"]=="fits_schedule")== (row["buffer_seconds"]>=0)
                assert result["coverage_partial"]==any(x["search_partial"] for x in slots)
            else:
                assert slots==[] and result.get("latest_sampled_fit_index") is None
            encoded=json.dumps(result)
            for private in ("PRIVATE-","trip_id","route_id","origin_id","destination_id",profile["name"],'"path"','"lat"','"lon"'):
                assert private not in encoded,private
            assert sha256(svc.memory_db.read_bytes()).hexdigest()==before
            records.append({"case":label,"control":control,"status":result["status"],"planner_calls":calls,
                            "sample_states":[x["status"] for x in slots],
                            "sample_margins_seconds":[x.get("buffer_seconds") for x in slots],
                            "latest_sampled_fit_index":result.get("latest_sampled_fit_index"),
                            "partial":result.get("coverage_partial")})
        with ExitStack() as stack:
            stack.enter_context(patch("socket.socket.connect",side_effect=deny))
            stack.enter_context(patch("transitsense.console.get_json",side_effect=deny))
            call("ordinary",expected=["fits_schedule","no_supported_option","no_supported_option"],margins=[12000,None,None],latest=0)
            call("zero",expected=["fits_schedule","no_supported_option","no_supported_option"],margins=[0,None,None],latest=0)
            call("late",expected=["estimated_late","no_supported_option","no_supported_option"],margins=[-300,None,None])
            call("after_deadline",expected=["estimated_late","not_checked_after_deadline","not_checked_after_deadline"],margins=[-1560,None,None],calls=1)
            night=BASE.replace(hour=23,minute=50)
            call("overnight",base=night,expected=["no_supported_option","no_supported_option","not_checked_after_deadline"],calls=2)
            call("without_deadline",expected_status="invalid_request",calls=0)
            def partial(*args,**kw):
                result=original(*args,**kw)
                if result["status"]=="no_route":
                    result["status"]="partial_no_option";result["coverage"]["search_truncated"]=True
                return result
            call("ordinary",wrapper=partial,expected=["fits_schedule","partial_no_option","partial_no_option"],
                 margins=[12000,None,None],latest=0,control="injected_partial_scope")
            call("ordinary",wrapper=lambda *a,**kw:None,expected=["unknown"]*3,control="injected_failed_planner")
            # Clock ticks deliberately simulate the between-sample soft budget.
            with patch.object(auto_departure_advisor,"_clock",side_effect=[0,0,26,26]):
                call("ordinary",expected=["fits_schedule","not_checked_budget","not_checked_budget"],margins=[12000,None,None],latest=0,calls=1,control="injected_budget")
            # Simulated observed revision replacement after first actual
            # planner call, without writing fixture memory.
            real_get=auto_commutes.get;changed=[False]
            def replaced(*args,**kwargs):
                r=real_get(*args,**kwargs)
                return {**r,"revision":"f"*32} if changed[0] else r
            def replace_after_plan(*args,**kwargs):
                result=original(*args,**kwargs);changed[0]=True;return result
            with patch.object(auto_commutes,"get",side_effect=replaced):
                call("ordinary",wrapper=replace_after_plan,expected_status="scope_changed",calls=1,control="injected_revision_change")
            # Real local source file signature changes after first planner
            # call, while memory remains untouched.
            def touch_after_plan(*args,**kwargs):
                result=original(*args,**kwargs)
                path=root/"bus.sqlite3";st=path.stat()
                os.utime(path,ns=(st.st_atime_ns,st.st_mtime_ns+1_000_000))
                return result
            call("ordinary",wrapper=touch_after_plan,expected_status="scope_changed",calls=1,control="source_signature_change")
            journal=root/"bus.sqlite3-wal";journal.touch()
            try:call("ordinary",expected_status="unavailable",calls=0,control="active_source_journal")
            finally:journal.unlink()
        assert not prohibited and sha256(svc.memory_db.read_bytes()).hexdigest()==before
    return {"label":"Controlled fictional automatic schedule samples; estimates only, no actual service",
            "metrics":{"controlled_cases":len(records),"mismatches":0,"external_provider_requests":0,
                       "model_calls":0,"memory_writes":0,
                       "planner_calls":sum(x["planner_calls"] for x in records),
                       "scope_changes_discarded":sum(x["status"]=="scope_changed" for x in records)},
            "cases":records}

if __name__=="__main__":
    print(json.dumps(run(),sort_keys=True,indent=2))
