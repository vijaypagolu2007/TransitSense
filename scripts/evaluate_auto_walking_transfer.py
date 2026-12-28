"""Controlled automatic walking transfers on fictional exact stops."""
from contextlib import closing,ExitStack
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import argparse,json,sqlite3,sys
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'tests'),str(ROOT/'scripts')]
from evaluate_walking_transfer import BASE,DEADLINE,FIX_IDS,fixture as transfer_fixture,verify_journey,instant
from evaluate_walk_to_stops import ro
from scripts.fixture_checks import validate_leg
from transitsense import routing
from transitsense.console import ConsoleService
from transitsense.walking import WalkingGraph
from test_v11_walk_multimodal import point

COUNTERS=('front_rows','back_rows','front_stops','back_stops','grid_checks','near_pairs','time_compatible_pairs','graph_checks','planning_calls')

def direct_proof(bus,leg,origin,dest,depart,deadline):
    assert (leg['from_stop_id'],leg['to_stop_id'])==(origin,dest)
    assert not bus.execute('SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1',(leg['trip_id'],)).fetchone()
    old=bus.row_factory;bus.row_factory=sqlite3.Row
    try:validate_leg(bus,leg,depart)
    finally:bus.row_factory=old
    a=instant(leg['arrival']);assert a>=instant(leg['departure'])>=depart
    return a<=deadline

def baseline(bus,origin,dest,depart,deadline):
    old=bus.row_factory;bus.row_factory=sqlite3.Row
    try:r=routing.plan_journeys(bus,origin,dest,depart,max_transfers=0,limit=3)
    finally:bus.row_factory=old
    assert r['status'] in ('ok','no_route')
    legs=[];excluded=0
    for j in r.get('journeys',[]):
        assert len(j['legs'])==1
        l=j['legs'][0]
        if bus.execute('SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1',(l['trip_id'],)).fetchone():excluded+=1;continue
        legs.append(l)
    fit=[direct_proof(bus,l,origin,dest,depart,deadline) for l in legs]
    return {'direct_options':len(legs),'deadline_fitting_direct_options':sum(fit),'excluded_frequency_options':excluded,'candidate_limit_reached':len(r.get('journeys',[]))>=3}

def verify_response(r,bus,graph,origin,dest,depart,deadline):
    status=r['status'];options=r.get('journeys',[])
    assert status in ('ok','no_route','partial_no_option','unsupported_walk','unavailable','invalid_request'),status
    assert bool(options)==(status=='ok') and len(options)<=3
    coverage=r.get('coverage',{});counts={k:coverage.get(k,0) for k in COUNTERS}
    assert all(type(v) is int and v>=0 for v in counts.values()),counts
    assert counts['front_rows']<=12000 and counts['back_rows']<=12000 and counts['grid_checks']<=12000 and counts['graph_checks']<=6
    assert counts['planning_calls']<=4
    partial=coverage.get('search_truncated',False);assert type(partial) is bool
    if status=='partial_no_option':assert partial
    if options:
        assert instant(r['depart_at'])==depart and instant(r['arrive_by'])==deadline
    direct=[];walks=[];arrivals=[];fits=[]
    seen=set()
    for j in options:
        legs=j['legs'];assert len(legs) in (1,2) and all(l.get('mode')=='bus' for l in legs)
        sig=tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in legs);assert sig not in seen;seen.add(sig)
        first,last=legs[0],legs[-1];assert first['from_stop_id']==origin and last['to_stop_id']==dest
        if len(legs)==1:
            assert j['transfers']==0 and not j.get('walks') and not j.get('transfer')
            fit=direct_proof(bus,first,origin,dest,depart,deadline);direct.append(fit)
        else:
            ids=(origin,first['to_stop_id'],last['from_stop_id'],dest);assert len(set(ids))==4
            proof=verify_journey(j,ids,bus,graph,depart,deadline);walks.append(proof);fit=proof['deadline_fitting']
        assert j['scheduled_deadline_status']==('within_schedule_only' if fit else 'after_schedule_only')
        arrivals.append(instant(last['arrival']));fits.append(fit)
        assert j['live_status']=='not_evaluated'
    if options:
        assert arrivals==sorted(arrivals),'Final arrival order is not chronological'
        assert r['selected']==0
        assert r['recommended_index']==next((i for i,x in enumerate(fits) if x),None)
    else:assert r.get('recommended_index') is None
    return {'status':status,'direct_options':len(direct),'walking_transfer_options':len(walks),'deadline_fitting_direct_options':sum(direct),'deadline_fitting_walking_options':sum(w['deadline_fitting'] for w in walks),'search_truncated':partial,**counts,'directed_edge_occurrences':sum(w['directed_edge_occurrences'] for w in walks),'minimum_mapped_transfer_m':min((w['mapped_distance_m'] for w in walks),default=None),'maximum_mapped_transfer_m':max((w['mapped_distance_m'] for w in walks),default=None),'minimum_connection_seconds':min((w['minimum_connection_seconds'] for w in walks),default=None),'minimum_actual_connection_seconds':min((w['scheduled_connection_seconds'] for w in walks),default=None),'minimum_remaining_wait_seconds':min((w['remaining_wait_seconds'] for w in walks),default=None)}

def check(svc,bus,graph,origin,dest,depart=BASE,deadline=DEADLINE):
    r=svc.dispatch('auto-bus-walk-transfer',{'origin_id':origin,'destination_id':dest,'depart_at':depart.isoformat(),'arrive_by':deadline.isoformat()})
    return verify_response(r,bus,graph,origin,dest,depart,deadline)

def aggregate(rows):
    return {'cases':len(rows),'direct_baseline_supported':sum(x['baseline']['direct_options']>0 for x in rows),'direct_baseline_deadline_fitting':sum(x['baseline']['deadline_fitting_direct_options']>0 for x in rows),'auto_supported':sum(x['automatic']['direct_options']+x['automatic']['walking_transfer_options']>0 for x in rows),'auto_deadline_fitting':sum(x['automatic']['deadline_fitting_direct_options']+x['automatic']['deadline_fitting_walking_options']>0 for x in rows),'auto_walking_transfer_supported':sum(x['automatic']['walking_transfer_options']>0 for x in rows),'auto_verified_walking_options':sum(x['automatic']['walking_transfer_options'] for x in rows),'auto_verified_direct_options':sum(x['automatic']['direct_options'] for x in rows),'auto_partial_searches':sum(x['automatic']['search_truncated'] for x in rows),'directed_edge_occurrences':sum(x['automatic']['directed_edge_occurrences'] for x in rows)}

# All synthetic scenarios use same exact endpoints; known transfer nodes are
# present in fictional source but never passed to auto discovery.
SYNTHETIC_CASES=(('automatic_walk_only','mapped_sufficient_wait'),('walk_beats_direct','mapped_sufficient_wait'),('direct_beats_walk','mapped_sufficient_wait'),('direct_survives_disconnected','disconnected_graph'),('direct_survives_graph_missing','mapped_sufficient_wait'),('insufficient_wait','insufficient_wait'),('stricter_rule_rejects','explicit_stricter_minimum'),('exact_minimum_met','explicit_minimum_met'),('prohibited_rule','forbidden_transfer'),('disconnected','disconnected_graph'),('oversized','oversized_detour'),('malformed_proof','invalid_walk_proof'),('wrong_occurrence','wrong_stop_occurrence'),('wrong_date','wrong_service_date'),('frequency_not_exact_trip','frequency_instance'),('same_stop_not_walk_change','mapped_sufficient_wait'),('request_budget','mapped_sufficient_wait'))

def add_direct(root,fast=False):
    with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:
        c.execute("INSERT INTO trips VALUES ('PRIVATE-direct','bus-route','weekday','Fictional destination',0)")
        secs=14*3600
        c.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',[('PRIVATE-direct',1,FIX_IDS[0],secs+300,secs+300,1,0,0),('PRIVATE-direct',2,FIX_IDS[-1],secs+(20 if fast else 55)*60,secs+(20 if fast else 55)*60,1,0,0)])

def run():
    calls=[];out=[]
    def deny(*a,**k):calls.append(True);raise AssertionError('No external/model requests')
    with TemporaryDirectory(prefix='auto-walk-fixture-') as tmp:
        for scenario,kind in SYNTHETIC_CASES:
            root=Path(tmp)/scenario;transfer_fixture(root,kind)
            if scenario in ('walk_beats_direct','direct_beats_walk','direct_survives_disconnected','direct_survives_graph_missing'):add_direct(root,fast=scenario=='direct_beats_walk')
            if scenario=='direct_survives_graph_missing':(root/'walk'/'walk.sqlite3').unlink()
            if scenario=='same_stop_not_walk_change':
                with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:c.execute('UPDATE stop_times SET stop_id=? WHERE trip_id=? AND sequence=1',(FIX_IDS[1],'PRIVATE-second'))
            svc=ConsoleService(root,root/'memory.sqlite3',walk_dir=root/'walk',shape_dir=root/'missing-shapes',clock=lambda:BASE,model_factory=deny,live_factory=deny)
            orig=WalkingGraph.route
            def damage(self,*a,**k):
                w=orig(self,*a,**k)
                if w and len(w['path'])>=3:w['path'][1]=point(12,12)
                return w
            with ExitStack() as stack:
                stack.enter_context(patch('transitsense.console.get_json',side_effect=deny));stack.enter_context(patch('socket.socket.connect',side_effect=deny))
                bus=stack.enter_context(closing(ro(root/'bus.sqlite3')));graph=stack.enter_context(closing(ro(root/'walk'/'walk.sqlite3'))) if scenario!='direct_survives_graph_missing' else None
                depart=BASE+timedelta(days=1) if scenario=='wrong_date' else BASE;deadline=depart+timedelta(hours=4)
                direct=baseline(bus,FIX_IDS[0],FIX_IDS[-1],depart,deadline)
                if scenario=='malformed_proof':stack.enter_context(patch.object(WalkingGraph,'route',damage))
                if scenario=='request_budget':
                    tick=[0]
                    def clock():
                        tick[0]+=1
                        return 0 if tick[0]==1 else 11
                    stack.enter_context(patch('transitsense.auto_walking_transfer.monotonic',side_effect=clock))
                auto=check(svc,bus,graph,FIX_IDS[0],FIX_IDS[-1],depart,deadline)
                if scenario in ('automatic_walk_only','walk_beats_direct','direct_beats_walk','exact_minimum_met'):
                    assert auto['walking_transfer_options']==1 and auto['minimum_mapped_transfer_m']==435 and auto['directed_edge_occurrences']==3,(scenario,auto)
                    assert auto['minimum_connection_seconds']==(900 if scenario=='exact_minimum_met' else 683)
                    assert auto['minimum_actual_connection_seconds']==900 and auto['minimum_remaining_wait_seconds']==517
                else:assert auto['walking_transfer_options']==0,(scenario,auto)
                if scenario in ('walk_beats_direct','direct_beats_walk','direct_survives_disconnected','direct_survives_graph_missing'):
                    assert direct['direct_options']==1 and auto['direct_options']==1,(scenario,auto)
                else:assert direct['direct_options']==0 and auto['direct_options']==0,(scenario,auto)
                if scenario=='direct_survives_graph_missing':assert auto['search_truncated']
                if scenario=='request_budget':assert auto['search_truncated'] and auto['walking_transfer_options']==0
                assert not svc.memory_db.exists() and not svc._source_cache and not calls
                out.append({'scenario':scenario,'baseline':direct,'automatic':auto})
    summary=aggregate(out)
    return {'label':'Controlled synthetic automatic walking change, no real outcomes','cases':out,'metrics':{**summary,'negative_walking_scenarios':len(out)-4,'false_walking_options_in_negative_controls':0,'external_provider_or_model_calls':len(calls),'automatic_memory_records':0,'raw_identity_exports':0},'limitations':['Fictional dated GTFS and OSM-like directed graph, no real feed requests.','Transfers discovered from two selected exact stop endpoints; mapped paths and scheduled connection margins independently checked.','Scheduled feasibility is not confirmed service, physical walking safety or transfer success. Bounded discovery is not exhaustive.']}

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(), indent=2, sort_keys=True))
