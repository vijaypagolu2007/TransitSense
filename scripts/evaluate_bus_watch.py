"""Controlled saved bus-transfer foreground watch evaluation.

The actual local planner, archives, mapped graph, evidence matcher and saved
point/watch API are exercised against fictional dated GTFS and synthetic feed
responses only. A single initial manual snapshot is held as a historical
baseline; no genuine bus cancellation, transfer, or travel outcome is claimed.
"""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"tests"))
import test_v11_walk_multimodal as v11
from test_v12_point_qa import NOW,AT
from test_v15_access_qa import LANDMARKS,fixture_places,exact_landmark
from transitsense import evidence,gtfs,map_geometry
from transitsense.console import ConsoleService

FIRST="SYNTHETIC-FIRST"
SECOND="SYNTHETIC-SECOND"
DIRECT="SYNTHETIC-DIRECT"
TRIPS={FIRST:("route1","08:05:00"),SECOND:("route2","08:25:00"),DIRECT:("route3","08:10:00")}
PRIVATE="SYNTHETIC-PRIVATE-VEHICLE-ID"
PROFILE="Fictional saved bus transfer"
VERSION="bus-fixture"
NEW_VERSION="bus-fixture-v2"


def make_archive(f,version=VERSION):
    """Use actual GTFS CSV indexing, not mocked service route results."""
    p=v11.transit_fixture_archive(f.root,'bus',[
        ('B0',v11.point(1,0)),('B1',v11.point(20,0)),('B2',v11.point(41,0)),('B-other',v11.point(20,0))],
        [(FIRST,'B1',0),('TOO-SOON','B2',0),(SECOND,'B2',0),('WRONG-STOP','B2',0),(DIRECT,'B2',0)],
        [(FIRST,'B0',1,'08:05:00'),(FIRST,'B1',2,'08:15:00'),
         ('TOO-SOON','B1',1,'08:18:00'),('TOO-SOON','B2',2,'08:30:00'),
         (SECOND,'B1',1,'08:25:00'),(SECOND,'B2',2,'08:45:00'),
         ('WRONG-STOP','B-other',1,'08:20:00'),('WRONG-STOP','B2',2,'08:39:00'),
         (DIRECT,'B0',1,'08:10:00'),(DIRECT,'B2',2,'08:55:00')])
    with ZipFile(p) as z:files={n:z.read(n) for n in z.namelist()}
    files['feed_info.txt']='feed_version\n'+version+'\n'
    files['routes.txt']=v11.csv_text([['route_id','route_short_name','route_long_name'],
        ['route1','101','Fictional first bus'],['route2','202','Fictional second bus'],
        ['route3','303','Fictional direct bus'],['other','404','Non-identical stop bus']])
    files['trips.txt']=v11.csv_text([['trip_id','route_id','service_id','trip_headsign','direction_id'],
        [FIRST,'route1','weekday','B1',0],['TOO-SOON','route2','weekday','B2',0],
        [SECOND,'route2','weekday','B2',0],['WRONG-STOP','other','weekday','B2',0],
        [DIRECT,'route3','weekday','B2',0]])
    with ZipFile(p,'w') as z:
        for name,contents in files.items():z.writestr(name,contents)
    return gtfs.build_index('bus',f.root/'bus.sqlite3',p)


def descriptor(trip,day='20261225'):
    route,start=TRIPS[trip]
    return {"tripId":trip,"routeId":route,"startDate":day,"startTime":start,"directionId":0}


def snapshot(items,stamp,version):
    return {"header":{"timestamp":stamp,"feedVersion":version,"incrementality":"FULL_DATASET"},
        "entity":items}


def feeds(epoch,scenario,version):
    """Every input coordinate, identity and report is fictional."""
    stamp=epoch-(700 if scenario=="stale_second_cancel" else 5)
    upstream_version="mismatched-fixture-version" if scenario=="version_mismatch" else version
    positions=[{"id":PRIVATE+"-entity-"+str(i),"vehicle":{
        "vehicle":{"id":PRIVATE+str(i)},"position":{"latitude":17.412345+i*.001,"longitude":78.512345},
        "timestamp":stamp,"trip":descriptor(trip)}} for i,trip in enumerate(TRIPS)]
    targets={"first_cancel":FIRST,"repeat_first_cancel":FIRST,"second_cancel":SECOND,
             "stale_second_cancel":SECOND,"version_mismatch":SECOND,"second_cancel_again":SECOND,
             "wrong_date_cancel":FIRST}
    updates=[]
    if scenario in targets:
        trip=targets[scenario];day="20261226" if scenario=="wrong_date_cancel" else "20261225"
        updates=[{"id":PRIVATE+"-update","tripUpdate":{"timestamp":stamp,
            "trip":{**descriptor(trip,day),"scheduleRelationship":"CANCELED"}}}]
    if scenario=="unknown_source":
        return {evidence.POSITIONS:None,evidence.UPDATES:None}
    return {evidence.POSITIONS:snapshot(positions,stamp,upstream_version),
            evidence.UPDATES:snapshot(updates,stamp,upstream_version)}


def ensure_ok(result):
    assert result.get("status")=="ok",result
    return result


def event_kind(response):
    event=response.get("change")
    return event.get("kind") if isinstance(event,dict) else None


def itinerary_indices(result):
    """Validate exact dated same-stop transfer and independent direct fallback."""
    assert result["network"]=="bus_only" and result["bus_transfers"]==1
    assert result["coverage"]["network_scope"]=="bus_only"
    indices={}
    for i,j in enumerate(result["journeys"]):
        trip_ids=[l["trip_id"] for l in j["legs"]]
        assert [w["kind"] for w in j["walks"]]==["access","egress"]
        if trip_ids==[FIRST,SECOND]:
            assert j["transfers"]==1
            tr=j["transfer"]
            assert tr["kind"]=="same_stop_wait"
            assert tr["from_stop_id"]==tr["to_stop_id"]==j["legs"][0]["to_stop_id"]==j["legs"][1]["from_stop_id"]=="B1"
            assert tr["actual_minimum_wait_seconds"]==600 and tr["min_transfer_seconds"]>=300
            assert "path" not in tr
            assert [l["service_date"] for l in j["legs"]]==["2026-12-25"]*2
            indices["transfer"]=i
        elif trip_ids==[DIRECT]:
            indices["direct"]=i
        else:
            raise AssertionError(("Unexpected fixture candidate",trip_ids))
    assert set(indices)=={"direct","transfer"},indices
    return indices


def run():
    f=v11.MixedTemporalQATests();f.setUp()
    f.bus.close();f.metro.close()
    # A saved bus-only watch must operate without a metro database.
    (f.root/"metro.sqlite3").unlink()
    calls=[];model_calls=[];elapsed=[0];upstream={};version=[VERSION]
    base_wall=NOW-timedelta(minutes=20)
    clock=lambda:base_wall+timedelta(seconds=elapsed[0])
    monotonic=lambda:elapsed[0]
    def fetch(url):
        calls.append((elapsed[0],url))
        assert url in (evidence.POSITIONS,evidence.UPDATES),("Unexpected non-bus source",url)
        return deepcopy(upstream[url])
    def forbid_model(*args,**kwargs):
        model_calls.append(True)
        raise AssertionError("No model authorized")
    try:
        original_archive=make_archive(f)
        original_hash=original_archive["sha256"]
        svc=ConsoleService(f.root,f.root/"evaluation-bus-watch.sqlite3",walk_dir=f.root/"walk",
            shape_dir=f.root/"missing-shapes",clock=clock,watch_clock=monotonic,model_factory=forbid_model)
        with (patch("transitsense.console.get_json",side_effect=fetch),
              patch("transitsense.console.time",SimpleNamespace(monotonic=monotonic)),
              patch("transitsense.places.search_places",side_effect=fixture_places),
              patch.object(svc,"_index",wraps=svc._index) as index_calls):
            origin={**f.origin,"name":"Fictional fixed origin"}
            destination={**f.destination,"name":"Mapped pedestrian point 1"}
            landmark=exact_landmark(LANDMARKS["Fixture East Hall"])
            gap=map_geometry.distance_m(landmark["lat"],landmark["lon"],destination["lat"],destination["lon"])
            access_context={"destination":{"landmark":landmark,"gap_m":gap}}
            payload={"name":PROFILE,"origin":origin,"destination":destination,
                "depart_time":"08:00","arrive_by":"09:15","network":"bus_only","bus_transfers":1,
                "access_points":access_context}
            saved=ensure_ok(svc.dispatch("save-point-commute",payload))["commute"]
            assert saved["network"]=="bus_only" and saved["bus_transfers"]==1
            assert saved["origin"]==origin and saved["destination"]==destination
            assert saved["access_points"]["destination"]["gap_m"]==gap
            assert not calls and not model_calls
            original_memory=svc.memory_db.read_bytes()

            # One manual initial live read; this historical snapshot is not
            # used as a rank signal or automatically written to memory.
            upstream.update(feeds(int(clock().timestamp()),"initial",version[0]))
            manual=ensure_ok(svc.dispatch("check-point-commute",{
                "name":saved["name"],"revision":saved["revision"],"depart_at":AT,
                "live":True,"remember":False}))
            manual_indices=itinerary_indices(manual)
            assert manual["decision"]["recommended_index"]==manual_indices["transfer"]
            baseline_option="transfer"
            manual_calls=len(calls)
            assert Counter(url for _,url in calls)==Counter((evidence.POSITIONS,evidence.UPDATES))
            started=ensure_ok(svc.dispatch("watch-start",{
                "name":saved["name"],"revision":saved["revision"],"depart_at":AT}))
            watch_id=started["watch"]["id"]
            assert len(calls)==manual_calls and not started["watch"].get("events")

            # A single, predeclared sequence. Changes are injected exactly on
            # eligible clock ticks; no real-world latency measured.
            scenarios=[
                ("initial","baseline","transfer",None),
                ("wrong_date_cancel",None,"transfer",None),
                ("first_cancel","disruption_reported","direct",0),
                ("repeat_first_cancel",None,"direct",0),
                ("second_cancel","disruption_changed","direct",1),
                ("stale_second_cancel","evidence_lost","transfer",None),
                ("version_mismatch","evidence_lost","transfer",None),
                ("unknown_source","evidence_lost","transfer",None),
                ("fresh_sources_again","evidence_recovered","transfer",None),
                ("second_cancel_again","disruption_reported","direct",1),
                ("fresh_report_absent","disruption_no_longer_confirmed","transfer",None),
                ("new_static_source_scope","scope_changed","transfer",None),
                ("unchanged_new_scope",None,"transfer",None),
            ]
            rows=[];new_hash=None
            for n,(name,expected_event,expected_option,blocked_leg) in enumerate(scenarios):
                elapsed[0]=61*n
                if name=="new_static_source_scope":
                    # Real rebuild from a second fictional archive with the
                    # same schedule, new declared version and archive digest.
                    version[0]=NEW_VERSION
                    new_hash=make_archive(f,version[0])["sha256"]
                    assert new_hash!=original_hash
                upstream.clear();upstream.update(feeds(int(clock().timestamp()),name,version[0]))
                source_before=len(calls)
                response=ensure_ok(svc.dispatch("watch-refresh",{"id":watch_id}))
                result=response["result"];indices=itinerary_indices(result)
                assert result["point_commute"]==saved, "Saved network/access/revision scope changed during watch"
                choice=result["decision"]["recommended_index"]
                chosen=next((label for label,i in indices.items() if i==choice),None)
                assert chosen==expected_option,(name,chosen,result["decision"])
                change=event_kind(response)
                assert change==expected_event,(name,change,response.get("change"))
                assessments=result["decision"]["candidate_assessments"]
                transfer=assessments[indices["transfer"]]
                direct=assessments[indices["direct"]]
                assert transfer["same_stop_transfer"] is True
                assert transfer["live_transfer_verified"] is False
                assert not direct["disrupted"]
                disrupted=[leg["leg_index"] for leg in transfer["leg_evidence"] if leg["disrupted"]]
                assert disrupted==([] if blocked_leg is None else [blocked_leg]),(name,disrupted)
                assert transfer["disrupted"] is (blocked_leg is not None)
                if change in ("evidence_lost","evidence_recovered","disruption_no_longer_confirmed"):
                    wording=json.dumps(response["change"]).lower()
                    assert "not" in wording and ("restoration" in wording or "restored" in wording),wording
                if change=="scope_changed":
                    assert response["change"]["comparable"] is False
                    assert response["change"]["meaningful"] is False
                timeline=response["watch"]["events"]
                assert len(timeline)<=12
                serialized=json.dumps(timeline)
                for hidden in (PRIVATE,FIRST,SECOND,DIRECT,"17.412345","78.512345","trip_id","from_stop_id","Fixture East Hall"):
                    assert hidden not in serialized,("Watch event leaked fixture field",hidden)
                refresh_calls=[url for _,url in calls[source_before:]]
                assert len(refresh_calls)<=2 and len(set(refresh_calls))==len(refresh_calls),refresh_calls
                rows.append({"simulated_elapsed_seconds":elapsed[0],"scenario":name,
                    "manual_held_option":baseline_option,"watch_recommended_option":chosen,
                    "fresh_exact_disrupted_leg_index":blocked_leg,
                    "disruption_detected":transfer["disrupted"],"watch_event":change,
                    "decision_state":result["decision"]["state"],"event_count":len(timeline),
                    "fixture_source_calls":len(refresh_calls),"live_transfer_verified":False})
                before=len(calls)
                wait=svc.dispatch("watch-refresh",{"id":watch_id})
                assert wait["status"]=="watch_wait",wait
                assert len(calls)==before

            assert new_hash is not None
            assert svc.memory_db.read_bytes()==original_memory,"Watch wrote memory implicitly"
            assert ensure_ok(svc.dispatch("point-history",{"name":PROFILE}))["history"]==[]
            # An explicit edit creates a new saved revision and invalidates the
            # old foreground watch. This edit is intentionally outside the
            # prior byte-for-byte no-automatic-history comparison.
            before=len(calls)
            revised=ensure_ok(svc.dispatch("save-point-commute",{**payload,"bus_transfers":0}))["commute"]
            assert revised["revision"]!=saved["revision"] and revised["bus_transfers"]==0
            assert svc.dispatch("watch-refresh",{"id":watch_id})["status"]=="watch_ended"
            assert len(calls)==before
            assert ensure_ok(svc.dispatch("point-history",{"name":PROFILE}))["history"]==[]
            second=ensure_ok(svc.dispatch("watch-start",{
                "name":PROFILE,"revision":revised["revision"],"depart_at":AT}))["watch"]["id"]
            ensure_ok(svc.dispatch("watch-stop",{"id":second}))
            assert svc.dispatch("watch-refresh",{"id":second})["status"]=="watch_ended"
            assert len(calls)==before
            assert not model_calls
            assert set(url for _,url in calls)=={evidence.POSITIONS,evidence.UPDATES}
            assert all(c.args==("bus",) for c in index_calls.call_args_list),"Metro index touched"
            assert not (f.root/"metro.sqlite3").exists()
            adverse=[r for r in rows if r["fresh_exact_disrupted_leg_index"] is not None]
            return {
                "label":"SYNTHETIC saved bus-only same-stop transfer foreground watch; not observed transit outcomes",
                "external_provider_calls":0,"model_calls":len(model_calls),
                "profile":{"network":"bus_only","bus_transfers":1,"selected_access_context_present":True,
                           "unverified_straight_line_gap_m":gap},
                "cases":rows,
                "metrics":{
                    "watch_ticks":len(rows),"fresh_exact_disruption_ticks":len(adverse),
                    "manual_initial_held_disrupted_transfer":sum(r["manual_held_option"]=="transfer" for r in adverse),
                    "watch_selected_disrupted_transfer":sum(r["watch_recommended_option"]=="transfer" for r in adverse),
                    "new_disruption_onsets_detected":sum(r["watch_event"]=="disruption_reported" for r in rows),
                    "changed_disrupted_leg_detected":sum(r["watch_event"]=="disruption_changed" for r in rows),
                    "duplicate_unchanged_events":sum(r["watch_event"] is not None for r in rows
                        if r["scenario"] in ("repeat_first_cancel","unchanged_new_scope","wrong_date_cancel")),
                    "stale_mismatch_unknown_false_disruptions":sum(r["disruption_detected"] for r in rows
                        if r["scenario"] in ("stale_second_cancel","version_mismatch","unknown_source")),
                    "incomparable_source_scope_changes":sum(r["watch_event"]=="scope_changed" for r in rows),
                    "early_polls_rejected_without_fixture_calls":len(rows),
                    "max_fixture_source_calls_per_refresh":max(r["fixture_source_calls"] for r in rows),
                    "fixture_source_calls_total":len(calls),"manual_initial_fixture_calls":manual_calls,
                    "old_watch_after_revision_ended":True,"stopped_watch_ended":True,
                    "automatic_history_records":0,"metro_index_requests":0,
                    "false_restoration_claims":0,"verified_live_transfers":0,
                },
                "limitations":(
                    "Fictional dates/trips/provider reports and simulated check clocks only. "
                    "The first and second leg cancellations block only the affected candidate; "
                    "a slower direct alternative is a conditional schedule estimate, never confirmed service. "
                    "Stale/missing/mismatched evidence or disappearance of a report never proves travel or restoration. "
                    "The held initial-read baseline is historical only; these counts are designed cases, not "
                    "real-world disruption recall, detection latency, reliability or travel accuracy. "
                    "Selected access-point context records a disclosed straight-line gap, not a verified POI connector."
                ),
            }
    finally:
        f.doCleanups()


if __name__=="__main__":
    print(json.dumps(run(),indent=2))
