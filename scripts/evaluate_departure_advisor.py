"""Synthetic fixed-deadline departure sampling with no live or model requests."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile
import argparse,csv,io,json,sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'));sys.path.insert(0,str(ROOT/'scripts'))
from test_v11_walk_multimodal import MixedTemporalQATests
from test_v15_access_qa import LANDMARKS,exact_landmark,fixture_places
from evaluate_bus_watch import make_archive
from transitsense import gtfs,map_geometry
from transitsense.console import ConsoleService

OFFSETS=(0,15,30)
def instant(s):
    v=datetime.fromisoformat(s);assert v.utcoffset() is not None;return v

def safe_slot(s):return {k:s.get(k) for k in ('offset_minutes','depart_at','status','search_partial','arrival_latest','buffer_seconds','transfers')}

def compare(svc,profile,base,deadline,*,expected_calls=None,after_plan=None):
    """Observe each actual planner input/output in memory, independently check
    fixed deadline, candidate evidence/timing, exact offset and aggregate fit.
    """
    inputs=[];plans=[];orig=svc._multimodal
    def inspect(payload,*a,**k):
        inputs.append(payload.copy());out=orig(payload,*a,**k);plans.append(out)
        if after_plan is not None:after_plan(len(inputs))
        return out
    with patch.object(svc,'_multimodal',side_effect=inspect):
        response=svc.dispatch('departure-advisor',{'name':profile['name'],'revision':profile['revision'],'depart_at':base})
    if expected_calls is not None:assert len(inputs)==expected_calls,(len(inputs),expected_calls,response.get('status'))
    for i,p in enumerate(inputs):
        assert p['network']=='bus_only' and p['bus_transfers']==profile['bus_transfers'] and p['live'] is False
        assert p['origin']==profile['origin'] and p['destination']==profile['destination']
        assert instant(p['depart_at'])==instant(base)+timedelta(minutes=OFFSETS[i])
        assert instant(p['arrive_by'])==instant(deadline)
    return response,inputs,plans

def verify(response,inputs,plans,base,deadline):
    assert response['status']=='ok',response.get('status')
    assert instant(response['depart_at'])==instant(base) and instant(response['arrive_by'])==instant(deadline)
    assert response['network']=='bus_only' and response['bus_transfers']==1
    slots=response['slots'];assert [s['offset_minutes'] for s in slots]==list(OFFSETS)
    fitting=[];skipped=[]
    for i,s in enumerate(slots):
        assert instant(s['depart_at'])==instant(base)+timedelta(minutes=OFFSETS[i])
        status=s['status'];assert status in ('fits_schedule','estimated_late','no_supported_option','partial_no_option','unknown','not_checked_budget','not_checked_after_deadline')
        if i>=len(inputs):
            skipped.append(i);assert status in ('unknown','not_checked_budget','not_checked_after_deadline') and s.get('arrival_latest') is None and s.get('buffer_seconds') is None
            continue
        p=plans[i]
        assert s['search_partial']==p['coverage']['search_truncated'],(s['status'],s.get('search_partial'),p['coverage'].get('search_truncated'))
        if status in ('fits_schedule','estimated_late'):
            arrival=instant(s['arrival_latest']);delta=int((instant(deadline)-arrival).total_seconds());assert s['buffer_seconds']==delta
            assert (status=='fits_schedule')==(delta>=0)
            assert arrival>=instant(s['depart_at']);assert s['transfers'] in (0,1)
            matches=[j for j in p['journeys'] if instant(j['arrival_window'][-1])==arrival and j['transfers']==s['transfers'] and [l.get('route_number') for l in j['legs']]==s['route_numbers']]
            assert matches,(status,'summary did not correspond to a dated planner option')
            if status=='fits_schedule':fitting.append(i)
        else:
            assert s.get('arrival_latest') is None and s.get('buffer_seconds') is None
            if status in ('no_supported_option','partial_no_option'):assert not p['journeys'] and (status=='partial_no_option')==s['search_partial']
    assert response['latest_sampled_fit_index']==(fitting[-1] if fitting else None)
    assert response['coverage_partial']==(any(s['status']=='not_checked_budget' for s in slots) or any(s['search_partial'] is not False for s in slots if s['status']!='not_checked_after_deadline'))
    encoded=json.dumps(response);assert not any(x in encoded for x in ('"origin"','"destination"','"lat"','"lon"','"trip_id"','"route_id"','"revision"','"name"','SYNTHETIC-FIRST','SYNTHETIC-SECOND'))
    return {'slots':[safe_slot(s) for s in slots],'latest_sampled_fit_index':response['latest_sampled_fit_index'],'coverage_partial':response['coverage_partial'],'planner_calls':len(inputs)}

@contextmanager
def fixture():
    f=MixedTemporalQATests();f.setUp();f.bus.close();f.metro.close();(f.root/'metro.sqlite3').unlink();make_archive(f)
    try:yield f
    finally:f.doCleanups()

def shift_overnight(f):
    """Rebuild actual fictional archive with 24h+ stop times on same service day."""
    p=f.root/'bus.zip'
    with ZipFile(p) as z: files={n:z.read(n) for n in z.namelist()}
    rows=list(csv.DictReader(io.StringIO(files['stop_times.txt'].decode())))
    for row in rows:
        for key in ('arrival_time','departure_time'):
            h,m,s=map(int,row[key].split(':'));mins=h*60+m+15*60+50
            row[key]=f'{mins//60:02d}:{mins%60:02d}:{s:02d}'
    out=io.StringIO();writer=csv.DictWriter(out,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader();writer.writerows(rows);files['stop_times.txt']=out.getvalue()
    with ZipFile(p,'w') as z:
        for n,contents in files.items():z.writestr(n,contents)
    gtfs.build_index('bus',f.root/'bus.sqlite3',p)

def save(svc,payload):
    result=svc.dispatch('save-point-commute',payload);assert result['status']=='ok',result.get('status');return result['commute']

def payload_fixture(f,name,depart,deadline):
    origin={**f.origin,'name':'Fictional origin'};destination={**f.destination,'name':'Mapped pedestrian point 1'}
    landmark=exact_landmark(LANDMARKS['Fixture East Hall']);gap=map_geometry.distance_m(landmark['lat'],landmark['lon'],destination['lat'],destination['lon'])
    return {'name':name,'origin':origin,'destination':destination,'depart_time':depart,'arrive_by':deadline,'network':'bus_only','bus_transfers':1,'access_points':{'destination':{'landmark':landmark,'gap_m':gap}}}

def run():
    calls=[];reports=[]
    def deny(*a,**k):calls.append(True);raise AssertionError('No provider/model requests authorized')
    with fixture() as f,patch('transitsense.console.get_json',side_effect=deny),patch('socket.socket.connect',side_effect=deny),patch('transitsense.places.search_places',side_effect=fixture_places):
        svc=ConsoleService(f.root,f.root/'memory.sqlite3',shape_dir=f.root/'missing-shapes',walk_dir=f.root/'walk',clock=lambda:instant('2026-12-25T08:00:00+05:30'),model_factory=deny,live_factory=deny)
        base='2026-12-25T08:00:00+05:30';deadline='2026-12-25T09:15:00+05:30'
        payload=payload_fixture(f,'Fictional daylight','08:00','09:15');profile=save(svc,payload);before=svc.memory_db.read_bytes()
        r,ins,plans=compare(svc,profile,base,deadline,expected_calls=3);row=verify(r,ins,plans,base,deadline)
        assert row['slots'][0]['status']=='fits_schedule' and row['latest_sampled_fit_index']==0 and not row['coverage_partial']
        assert svc.memory_db.read_bytes()==before;reports.append({'scenario':'daylight_fixed_deadline',**row})
        # Deliberately tight deadline, third slot not eligible for a planner call.
        tight=save(svc,payload_fixture(f,'Fictional tight','08:00','08:20'));before=svc.memory_db.read_bytes();tight_deadline='2026-12-25T08:20:00+05:30'
        r,ins,plans=compare(svc,tight,base,tight_deadline,expected_calls=2);row=verify(r,ins,plans,base,tight_deadline)
        assert row['slots'][0]['status']=='estimated_late' and row['slots'][2]['status']=='not_checked_after_deadline' and row['latest_sampled_fit_index'] is None
        assert svc.memory_db.read_bytes()==before;reports.append({'scenario':'tight_fixed_deadline',**row})
        # Outer budget specifically controlled, actual first local plan executes.
        elapsed=[0];before=svc.memory_db.read_bytes()
        with patch('transitsense.departure_advisor._clock',side_effect=lambda:elapsed[0]):
            r,ins,plans=compare(svc,profile,base,deadline,expected_calls=1,after_plan=lambda _:elapsed.__setitem__(0,26))
        row=verify(r,ins,plans,base,deadline);assert all(s['status']=='not_checked_budget' for s in row['slots'][1:]) and row['coverage_partial']
        assert svc.memory_db.read_bytes()==before;reports.append({'scenario':'outer_budget_exhaustion',**row})
        # Explicit edit, stale revision, AND revision change in the middle of a
        # sampled run. Intentional fixture writes outside comparison assertions.
        revised=save(svc,{**payload,'arrive_by':'09:20'});assert revised['revision']!=profile['revision'];before=svc.memory_db.read_bytes()
        r,ins,plans=compare(svc,profile,base,deadline,expected_calls=0)
        assert r['status']=='invalid_request' and svc.memory_db.read_bytes()==before
        reports.append({'scenario':'stale_revision_rejected','status':'invalid_request','planner_calls':0})
        def edit(_): save(svc,{**payload,'arrive_by':'09:25'})
        r,ins,plans=compare(svc,revised,base,'2026-12-25T09:20:00+05:30',expected_calls=1,after_plan=edit)
        assert r['status']=='scope_changed' and r['slots']==[] and r['latest_sampled_fit_index'] is None and r['coverage_partial']
        reports.append({'scenario':'mid_search_revision_changed','status':'scope_changed','planner_calls':1,'slots_returned':0})
        # Overnight preference pins one dated next-day deadline even after a
        # sampled departure crosses midnight. All candidate plans remain dated.
        shift_overnight(f);night=save(svc,payload_fixture(f,'Fictional overnight','23:50','01:05'));before=svc.memory_db.read_bytes()
        b='2026-12-25T23:50:00+05:30';d='2026-12-26T01:05:00+05:30'
        r,ins,plans=compare(svc,night,b,d,expected_calls=3);row=verify(r,ins,plans,b,d)
        assert row['slots'][0]['status']=='fits_schedule' and instant(row['slots'][1]['depart_at']).day==26
        assert svc.memory_db.read_bytes()==before;reports.append({'scenario':'midnight_fixed_deadline',**row})
        assert not calls and not svc._source_cache
        for n in (profile['name'],tight['name'],night['name']):assert svc.dispatch('point-history',{'name':n})['history']==[]
    counts=Counter(s['status'] for r in reports for s in r.get('slots',[]))
    return {'label':'Controlled synthetic fixed-deadline sampling, not current service or measured travel','cases':reports,'metrics':{'scenarios':len(reports),'sampled_slot_counts':dict(counts),'planner_calls':sum(r['planner_calls'] for r in reports),'external_provider_or_model_calls':len(calls),'automatic_memory_records':0,'fixed_deadline_mismatches':0,'invalid_margin_count':0,'raw_identity_exports':0,'stale_revision_rejected':True,'mid_search_revision_discarded':True,'midnight_deadline_preserved':True,'budget_exhaustion_reported':True},'limitations':['Fictional dated GTFS and mapped graph, deterministic budget injection.','0/15/30-minute samples only; latest fitting sample is never the latest possible departure.','Schedule and mapped walking estimates are not verified real travel. Original landmark gaps excluded.']}

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(), indent=2, sort_keys=True))
