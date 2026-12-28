"""Controlled exact-dated history retrieval comparison, read-only after setup.

Uses local synthetic GTFS, walking graph and derived SQLite history; optional
scripted tool responses are never real model calls. Reports aggregate outcome
flags only. No real provider, model, user memory or raw identifiers.
"""
from contextlib import closing
from contextlib import ExitStack
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.evaluate_commute_agent import Harness, NAME
from scripts.evaluate_auto_decision import BASE
from transitsense import auto_commutes, commute_agent
from transitsense.gemini import GeminiError

# Expected comparison states set before executing the retrieval controller.
CASES=(
    ("exact_date_intervening",True,True,False,None),
    ("no_exact_date",False,False,True,None),
    ("newer_same_date_schedule",False,False,True,None),
    ("newer_same_date_source_conflict",False,False,True,None),
    ("newer_same_date_invalid",False,False,False,None),
    ("quota_after_history",True,True,False,"quota"),
    ("expired_live_after_history",False,False,True,"delay"),
)


def run():
    records=[]
    for label,comparable,changed,scope_changed,model_mode in CASES:
        with TemporaryDirectory(prefix="v31-history-control-") as work:
            h=Harness(Path(work)/"fixture","history-scope")
            with ExitStack() as stack:
                stack.enter_context(patch("transitsense.console.get_json",side_effect=h.fetch))
                stack.enter_context(patch("transitsense.console.time",SimpleNamespace(monotonic=lambda:h.elapsed)))
                stack.enter_context(patch("socket.socket.connect",side_effect=h.denied))
                stack.enter_context(patch("transitsense.gemini._post",side_effect=h.denied))
                revision=h.profile["revision"]
                def remember(depart,live):
                    outcome=h.svc.dispatch("check-auto-commute",{"name":NAME,"revision":revision,
                         "depart_at":depart.isoformat(),"live":live,"remember":True})
                    assert outcome["status"] in ("ok","no_route","partial_no_option")
                    assert outcome["memory_change"]["recorded"] is True
                    stamp=outcome["checked_at"];h.advance(61)
                    return stamp
                if label!="no_exact_date":remember(BASE,True)
                latest_same=None
                if label=="newer_same_date_schedule":latest_same=remember(BASE,False)
                if label in ("newer_same_date_source_conflict","newer_same_date_invalid"):latest_same=remember(BASE,True)
                remember(BASE+timedelta(minutes=15),False)
                h.provider_scenario="first_cancel" if model_mode=="delay" else "fresh"
                h.provider_requests.clear()
                before=h.digest()
                def history(name,r):
                    rows=h.history_read(name,r)
                    if label in ("newer_same_date_source_conflict","newer_same_date_invalid"):
                        for row in rows:
                            if row["checked_at"]==latest_same:
                                if label=="newer_same_date_source_conflict":row["summary"]["feed_version"]="fixture-source-changed"
                                else:row["summary"]["state"]="invalid"
                    return rows
                calls=[];actions=iter(("get_current","get_history","get_preferences","finish") if model_mode=="delay" else ("get_history",))
                class Model:
                    def next_action(_,question,declarations,history):
                        calls.append(deepcopy((question,declarations,history)))
                        if model_mode=="quota" and len(calls)==2:
                            raise GeminiError("Gemini rate limit or quota exceeded (HTTP 429).")
                        tool=next(actions)
                        if model_mode=="delay" and tool=="finish":h.advance(120)
                        return {"name":tool,"args":{},"raw_content":{"role":"model","parts":[{"functionCall":{"name":tool,"args":{}}}]}}
                result=commute_agent.run_commute_agent(name=NAME,revision=revision,depart_at=BASE.isoformat(),
                    get_profile=h.profile_read,get_decision=h.decision_read,get_history=history,clock=lambda:h.now,
                    focus="changes",live=True,use_model=model_mode is not None,model_factory=Model)
                assert result["status"]=="ok" and result["memory_written"] is False
                assert result["model_calls"]==len(calls)
                evidence={r["id"]:r["data"] for r in result["evidence"]}
                assert set(evidence)=={"P1","D1","H1"}
                current=evidence["D1"]
                comparison=evidence["H1"]["comparison"]
                assert (comparison["comparable"],comparison["changed"],comparison["scope_changed"])==(comparable,changed,scope_changed)
                assert current["recommended_option"]==1
                assert current["live_expired_schedule_fallback"]==(model_mode=="delay")
                assert current["live_checked"]==(model_mode!="delay")
                assert len(h.decisions)==1 and len(h.histories)==1 and len(h.provider_requests)==2
                assert not h.external and h.digest()==before
                text=json.dumps(result)
                outbound=json.dumps(calls)
                for forbidden in (NAME,revision,"PRIVATE-origin","PRIVATE-destination","candidate_scope_key","scope_key","feed_sha256"):
                    assert forbidden not in text and forbidden not in outbound
                assert "2026-12-25" not in outbound and "14:00" not in outbound
                used_exact="latest earlier valid remembered check for this exact dated sample" in comparison["note"]
                assert used_exact==(label not in ("no_exact_date","newer_same_date_invalid"))
                if label=="newer_same_date_invalid":
                    assert evidence["H1"]["valid_count"]==2 and evidence["H1"]["discarded_count"]==1
                    assert "could not be validated" in comparison["note"]
                records.append({"case":label,"comparison_comparable":comparison["comparable"],
                    "comparison_changed":comparison["changed"],"scope_changed":comparison["scope_changed"],
                    "selected_exact_dated_baseline":used_exact,"current_recommendation_unchanged":True,
                    "current_live_expired":current["live_expired_schedule_fallback"],
                    "fixture_model_calls":len(calls),"model_status":result["model_status"],
                    "fixture_provider_calls":len(h.provider_requests),"memory_unchanged":True})
    # Production dispatch with a corrupt newest same-date stored row: the
    # legacy list still filters it, agent-only envelope must count it and
    # suppress comparison rather than misdescribe the older valid sample.
    with TemporaryDirectory(prefix="v31-stored-history-") as work:
        h=Harness(Path(work)/"fixture","stored-invalid")
        with ExitStack() as stack:
            stack.enter_context(patch("transitsense.console.get_json",side_effect=h.fetch))
            stack.enter_context(patch("transitsense.console.time",SimpleNamespace(monotonic=lambda:h.elapsed)))
            stack.enter_context(patch("socket.socket.connect",side_effect=h.denied))
            revision=h.profile["revision"]
            for i,depart in enumerate((BASE,BASE,BASE+timedelta(minutes=15))):
                row=h.svc.dispatch("check-auto-commute",{"name":NAME,"revision":revision,"depart_at":depart.isoformat(),
                     "remember":True,"live":i<2})
                assert row["memory_change"]["recorded"]
                if i==1:newest_same=row["checked_at"]
                h.advance(61)
            with closing(sqlite3.connect(h.svc.memory_db)) as db, db:
                db.execute("UPDATE auto_commute_history SET summary=? WHERE name=? AND revision=? AND checked_at=?",
                           ('{"PRIVATE-invalid":"PRIVATE-data"}',NAME,revision,newest_same))
            legacy=auto_commutes.history(h.svc.memory_db,NAME,revision)
            assert len(legacy)==2
            h.provider_scenario="fresh";h.provider_requests.clear()
            before=h.digest()
            result=h.svc.dispatch("auto-commute-agent",{"name":NAME,"revision":revision,"depart_at":BASE.isoformat(),
                        "focus":"changes","live":True,"use_model":False})
            assert result["status"]=="ok" and result["memory_written"] is False
            evidence={r["id"]:r["data"] for r in result["evidence"]}
            history=evidence["H1"];comparison=history["comparison"]
            assert (history["valid_count"],history["discarded_count"])==(2,1)
            assert not comparison["comparable"] and not comparison["changed"] and not comparison["scope_changed"]
            assert "could not be validated" in comparison["note"] and "different departure" not in comparison["note"]
            assert evidence["D1"]["recommended_option"]==1
            assert h.digest()==before and not h.external and len(h.provider_requests)==2
            assert "PRIVATE-invalid" not in json.dumps(result) and "PRIVATE-data" not in json.dumps(result)
            records.append({"case":"production_stored_invalid","comparison_comparable":False,"comparison_changed":False,
                "scope_changed":False,"selected_exact_dated_baseline":False,"current_recommendation_unchanged":True,
                "current_live_expired":False,"fixture_model_calls":0,"model_status":"not_requested",
                "fixture_provider_calls":2,"memory_unchanged":True,"discarded_records":1})
    # Explicit controlled rollback projection: no cherry-picking past a newer
    # same-date incompatible source generation. The production retrieval path
    # has independently exercised source mismatch and live-scope mismatch.
    with TemporaryDirectory(prefix="v31-history-rollback-") as work:
        h=Harness(Path(work)/"fixture","rollback")
        with ExitStack() as stack:
            stack.enter_context(patch("transitsense.console.get_json",side_effect=h.fetch))
            stack.enter_context(patch("transitsense.console.time",SimpleNamespace(monotonic=lambda:h.elapsed)))
            stack.enter_context(patch("socket.socket.connect",side_effect=h.denied))
            rev=h.profile["revision"]
            for dep in (BASE,BASE,BASE+timedelta(minutes=15)):
                r=h.svc.dispatch("check-auto-commute",{"name":NAME,"revision":rev,"depart_at":dep.isoformat(),
                     "live":dep==BASE,"remember":True})
                assert r["memory_change"]["recorded"];h.advance(61)
            before=h.digest();h.provider_requests.clear()
            rows=auto_commutes.history(h.svc.memory_db,NAME,rev)
            valid,_=commute_agent._history_rows(rows,rev,h.now)
            same=[r for r in valid if r["depart_at"]==BASE.isoformat()]
            current=deepcopy(same[0]);current["checked_at"]=valid[0]["checked_at"]+1
            source=next(iter(current["source_timestamps"]))
            current["source_timestamps"][source]-=1
            result=commute_agent._history_projection(valid,0,current)["comparison"]
            assert not result["comparable"] and not result["changed"] and "moved backwards" in result["note"]
            assert "latest earlier valid remembered check for this exact dated sample" in result["note"]
            assert h.digest()==before and not h.external and not h.provider_requests
            records.append({"case":"projection_source_rollback","comparison_comparable":False,"comparison_changed":False,
                "scope_changed":False,"selected_exact_dated_baseline":True,"current_recommendation_unchanged":True,
                "current_live_expired":False,"fixture_model_calls":0,"model_status":"not_requested",
                "fixture_provider_calls":0,"memory_unchanged":True})
    return {"label":"Controlled synthetic exact-date remembered-check comparison; no actual service or user history",
            "metrics":{"controlled_cases":len(records),"mismatches":0,"external_provider_requests":0,
                       "model_calls":0,"memory_writes":0,
                       "exact_dated_baselines":sum(r["selected_exact_dated_baseline"] for r in records),
                       "incomparable_controls":sum(not r["comparison_comparable"] for r in records),
                       "fixture_provider_calls":sum(r["fixture_provider_calls"] for r in records),
                       "fixture_model_calls":sum(r["fixture_model_calls"] for r in records)},
            "cases":records}

if __name__=="__main__":print(json.dumps(run(),sort_keys=True,indent=2))
