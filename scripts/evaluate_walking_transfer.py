"""Controlled explicit four-stop walking transfers on fictional schedules."""
from collections import Counter
from contextlib import closing,ExitStack
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import argparse,json,math,sqlite3,sys
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'tests'),str(ROOT/'scripts')]
from test_v11_walk_multimodal import point,node,way,create_walk_graph,transit_fixture_archive
from evaluate_walk_to_stops import ro,metres,coords,verify_candidate
from scripts.fixture_checks import validate_leg
from transitsense import gtfs
from transitsense.console import ConsoleService
from transitsense.walking import WalkingGraph

BASE=datetime(2026,12,25,14,tzinfo=timezone(timedelta(hours=5,minutes=30)))
DEADLINE=BASE+timedelta(hours=4)
FIELDS=('origin_id','transfer_from_id','transfer_to_id','destination_id')
FIX_IDS=('PRIVATE-origin','PRIVATE-alight','PRIVATE-board','PRIVATE-destination')

def instant(v):
    d=datetime.fromisoformat(v);assert d.utcoffset() is not None;return d

def exact_stop(bus,sid):
    row=bus.execute('SELECT name,lat,lon,location_type FROM stops WHERE stop_id=?',(sid,)).fetchone();assert row and row[3] in (0,None)
    return {'stop_id':sid,'name':row[0],'lat':row[1],'lon':row[2]}

def explicit_rules(bus,a,b):
    aa=bus.execute('SELECT parent_station FROM stops WHERE stop_id=?',(a,)).fetchone()[0]
    bb=bus.execute('SELECT parent_station FROM stops WHERE stop_id=?',(b,)).fetchone()[0]
    rules=[]
    for x in set((a,aa))-{None,''}:
        for y in set((b,bb))-{None,''}:
            rules.extend(bus.execute('SELECT transfer_type,min_transfer_time FROM transfers WHERE from_stop_id=? AND to_stop_id=?',(x,y)))
    assert all(t in (0,1,2) and (m is None or isinstance(m,int) and m>=0) for t,m in rules)
    return max((m or 0 for _,m in rules),default=0)

def verify_journey(j,ids,bus,graph,depart,deadline):
    legs=j['legs'];assert len(legs)==2 and legs[0]['trip_id']!=legs[1]['trip_id']
    assert all(l.get('mode')=='bus' for l in legs)
    a,b,c,d=ids
    assert (legs[0]['from_stop_id'],legs[0]['to_stop_id'],legs[1]['from_stop_id'],legs[1]['to_stop_id'])==ids
    assert all(not bus.execute('SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1',(l['trip_id'],)).fetchone() for l in legs)
    first,second=legs;tr=j['transfer'];assert tr['kind']=='walking_stop_change' and (tr['from_stop_id'],tr['to_stop_id'])==(b,c)
    old=bus.row_factory;bus.row_factory=sqlite3.Row
    try:
        validate_leg(bus,first,depart);validate_leg(bus,second,instant(first['arrival']))
    finally:bus.row_factory=old
    arr,dep=instant(first['arrival']),instant(second['departure']);connection=int((dep-arr).total_seconds())
    assert connection>0 and instant(second['arrival'])>=dep
    assert len(j['walks'])==1;walk=j['walks'][0];start=exact_stop(bus,b);finish=exact_stop(bus,c)
    finish['straight_line_m']=round(metres(coords(start),coords(finish)));finish['walk']=walk
    graph_sha=graph.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
    proof=verify_candidate(finish,start,bus,graph,graph_sha)
    path = list(map(coords, walk['path']))
    total = math.fsum(metres(a,b) for a,b in zip(path,path[1:]))
    total += metres(coords(start),path[0]) + metres(path[-1],coords(finish))
    assert total <= 600 + 1e-6
    mapped = math.ceil(walk['mapped_distance_m']/1.2)
    elapsed = math.ceil((total-1e-6)/1.2)
    assert walk['graph_elapsed_seconds'] == elapsed
    gap = max(math.ceil((walk['origin_snap_m']+walk['destination_snap_m']+1)/1.2), elapsed-mapped)
    rule = explicit_rules(bus,b,c)
    assert tr['mapped_walk_seconds']==mapped and tr['assumed_gap_seconds']==gap and tr['buffer_seconds']==300 and tr['explicit_min_seconds']==rule
    minimum=max(mapped+gap+300,rule)
    assert tr['min_total_seconds']==minimum and tr['actual_connection_seconds']==connection>=minimum
    assert tr['actual_wait_seconds']==connection-mapped-gap>=300
    assert instant(walk['departure'])==arr and (instant(walk['arrival'])-arr).total_seconds()==mapped
    fit=instant(second['arrival'])<=deadline
    assert j['scheduled_deadline_status']==('within_schedule_only' if fit else 'after_schedule_only')
    return {'mapped_distance_m':walk['mapped_distance_m'],'mapped_walk_seconds':mapped,'origin_gap_m':walk['origin_snap_m'],'destination_gap_m':walk['destination_snap_m'],'assumed_gap_seconds':gap,'minimum_connection_seconds':minimum,'scheduled_connection_seconds':connection,'remaining_wait_seconds':tr['actual_wait_seconds'],'directed_edge_occurrences':proof['directed_edge_occurrences'],'deadline_fitting':fit}

def check(svc,ids,bus,graph,*,depart=BASE,deadline=DEADLINE):
    r=svc.dispatch('bus-walk-transfer',{**dict(zip(FIELDS,ids)),'depart_at':depart.isoformat(),'arrive_by':deadline.isoformat()})
    status=r['status'];assert status in ('ok','no_route','partial_no_option','unsupported_walk','unavailable','invalid_request'),status
    options=r.get('journeys',[]);assert len(options)<=3 and (status=='ok')==bool(options)
    cover=r.get('coverage',{});partial=cover.get('search_truncated',False);calls=cover.get('planning_calls',0);assert 0<=calls<=4
    if options:
        assert instant(r['depart_at'])==depart and instant(r['arrive_by'])==deadline
        proofs=[verify_journey(j,ids,bus,graph,depart,deadline) for j in options]
    else:proofs=[]
    return {'status':status,'verified_options':len(proofs),'planning_calls':calls,'search_truncated':partial,'deadline_fitting_options':sum(x['deadline_fitting'] for x in proofs),'directed_edge_occurrences':sum(x['directed_edge_occurrences'] for x in proofs),'mapped_distance_m':proofs[0]['mapped_distance_m'] if proofs else None,'mapped_walk_seconds':proofs[0]['mapped_walk_seconds'] if proofs else None,'assumed_gap_seconds':proofs[0]['assumed_gap_seconds'] if proofs else None,'origin_gap_m':proofs[0]['origin_gap_m'] if proofs else None,'destination_gap_m':proofs[0]['destination_gap_m'] if proofs else None,'minimum_connection_seconds':proofs[0]['minimum_connection_seconds'] if proofs else None,'minimum_actual_connection_seconds':min((x['scheduled_connection_seconds'] for x in proofs),default=None),'minimum_remaining_wait_seconds':min((x['remaining_wait_seconds'] for x in proofs),default=None)}

SCENARIOS=('mapped_sufficient_wait','insufficient_wait','explicit_stricter_minimum','explicit_minimum_met','forbidden_transfer','disconnected_graph','oversized_detour','invalid_walk_proof','wrong_stop_occurrence','wrong_service_date','frequency_instance','request_budget_exhausted')

def fixture(root,scenario):
    root.mkdir();o,a,b,d=FIX_IDS
    pts=[(o,point(-4,-.1)),(a,point(0,-.1)),(b,point(2,-.1)),(d,point(6,-.1))]
    first='PRIVATE-first';second='PRIVATE-second';dep='14:25:00'
    if scenario=='insufficient_wait':dep='14:19:00'
    # Explicit wrong order has no dated boardingâ†’alighting occurrence.
    first_points=[(first,o,1,'14:00:00'),(first,a,2,'14:10:00')]
    if scenario=='wrong_stop_occurrence':first_points=[(first,a,1,'14:00:00'),(first,o,2,'14:10:00')]
    archive=transit_fixture_archive(root,'bus',pts,[(first,a,0),(second,d,0)],first_points+[(second,b,1,dep),(second,d,2,'14:40:00')]);gtfs.build_index('bus',root/'bus.sqlite3',archive)
    with closing(sqlite3.connect(root/'bus.sqlite3')) as conn, conn:
        if scenario=='explicit_stricter_minimum':conn.execute('INSERT INTO transfers VALUES (?,?,?,?)',(a,b,2,1200))
        if scenario=='explicit_minimum_met':conn.execute('INSERT INTO transfers VALUES (?,?,?,?)',(a,b,2,900))
        if scenario=='forbidden_transfer':conn.execute('INSERT INTO transfers VALUES (?,?,?,?)',(a,b,3,None))
        if scenario=='frequency_instance':conn.execute('INSERT INTO frequencies VALUES (?,?,?,?,?)',(second,14*3600+25*60,14*3600+26*60,60,1))
    nodes=[node(1,0,0),node(2,0,1),node(3,2,1),node(4,2,0)];ways=[way([1,2,3,4])]
    if scenario=='disconnected_graph':ways=[way([1,2]),way([3,4])]
    if scenario=='oversized_detour':nodes=[node(1,0,0),node(2,0,3),node(3,2,3),node(4,2,0)]
    create_walk_graph(root/'walk',nodes,ways)

def run():
    calls=[];out=[]
    def deny(*a,**k):calls.append(True);raise AssertionError('No external or model requests')
    with TemporaryDirectory(prefix='walking-transfer-fixture-') as tmp:
        for scenario in SCENARIOS:
            root=Path(tmp)/scenario;fixture(root,scenario);svc=ConsoleService(root,root/'memory.sqlite3',walk_dir=root/'walk',shape_dir=root/'missing-shapes',clock=lambda:BASE,model_factory=deny,live_factory=deny)
            original=WalkingGraph.route
            def damage(self,*a,**k):
                w=original(self,*a,**k);assert w and len(w['path'])>=3;w['path'][1]=point(12,12);return w
            with ExitStack() as stack:
                stack.enter_context(patch('transitsense.console.get_json',side_effect=deny));stack.enter_context(patch('socket.socket.connect',side_effect=deny))
                bus=stack.enter_context(closing(ro(root/'bus.sqlite3')));graph=stack.enter_context(closing(ro(root/'walk'/'walk.sqlite3')))
                if scenario=='invalid_walk_proof':stack.enter_context(patch.object(WalkingGraph,'route',damage))
                if scenario=='request_budget_exhausted':stack.enter_context(patch('transitsense.walking_bus_transfer.monotonic',side_effect=iter((0,11,11,11,11,11,11))))
                depart=BASE+timedelta(days=1) if scenario=='wrong_service_date' else BASE
                row=check(svc,FIX_IDS,bus,graph,depart=depart,deadline=depart+timedelta(hours=4))
                positive=scenario in ('mapped_sufficient_wait','explicit_minimum_met')
                if positive:
                    assert row['status']=='ok' and row['verified_options']==1,(scenario,row)
                    assert row['mapped_distance_m']==435 and row['directed_edge_occurrences']==3 and row['minimum_actual_connection_seconds']==900
                    assert row['minimum_connection_seconds']==(900 if scenario=='explicit_minimum_met' else 683)
                else:
                    assert row['verified_options']==0,(scenario,row)
                    if scenario in ('disconnected_graph','oversized_detour','invalid_walk_proof'):assert row['status']=='unsupported_walk' and row['planning_calls']==0
                    elif scenario!='request_budget_exhausted':assert row['status']=='no_route'
                    if scenario=='forbidden_transfer':assert row['planning_calls']==0
                    if scenario=='request_budget_exhausted':assert row['status']=='partial_no_option' and row['planning_calls']==0 and row['search_truncated']
                assert not svc.memory_db.exists() and not svc._source_cache and not calls
                out.append({'scenario':scenario,**row})
    return {'label':'Controlled synthetic explicit walking transfer, not actual connections or service','cases':out,'metrics':{'scenarios':len(out),'status_counts':dict(Counter(r['status'] for r in out)),'verified_options':sum(r['verified_options'] for r in out),'negative_control_scenarios':len(out)-2,'false_options_in_negative_controls':0,'directed_edge_occurrences':sum(r['directed_edge_occurrences'] for r in out),'external_provider_or_model_calls':len(calls),'automatic_memory_records':0,'raw_identity_exports':0},'limitations':['Fictional exact dated schedules and directed graph only.','Mapped walking, separately assumed gap allowance, and minimum five-minute scheduled buffer do not verify physical transfer success.','Explicit pilot checks four chosen stop IDs, not automatic transfer discovery or exhaustive coverage.']}

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(), indent=2, sort_keys=True))
