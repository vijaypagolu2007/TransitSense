"""Synthetic seven-event decision replay with an independent SQL oracle."""
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from scripts.fixture_checks import check_shape
from scripts.evaluate_auto_decision import fixture, FIX_IDS, BASE
from scripts.evaluate_point_bus_auto import metres, coords, ro
from transitsense.console import ConsoleService
from scripts.evaluate_auto_walking_transfer import verify_response
from transitsense import agent, evidence, auto_transfer_decisions as policy
from transitsense.point_decisions import static_leg_key

SCENARIOS=('fresh_empty','exact_cancellation','exact_boarding_skip','stale_cancellation',
           'unavailable','unrelated_date_cancel','route_only')
CASE_TIMEOUT=35
ADVERSE={'exact_cancellation','exact_boarding_skip'}

class GateError(Exception):
    """Fixed safe verification error."""


def digest(obj):
    return sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()


def paths_for(index,walk,shape):
    return (Path(index)/'bus.sqlite3',Path(walk)/'walk.sqlite3',Path(shape)/'bus-shapes.sqlite3')


def resolve(svc,endpoint,bus):
    r=svc.dispatch('point-catalog',{'query':endpoint['name'],'limit':20})
    matches=[x for x in r.get('candidates',[]) if all(x.get(k)==endpoint[k] for k in
             ('name','kind','entry_type','coordinate_basis'))]
    if r.get('status')!='ok' or len(matches)!=1 or digest(matches[0])!=endpoint['resolved_endpoint_sha256']:
        raise GateError('endpoint_scope_mismatch')
    x=matches[0]
    row=bus.execute('SELECT name,lat,lon,location_type FROM stops WHERE stop_id=?',(x['stop_id'],)).fetchone()
    if row!=(x['name'],x['lat'],x['lon'],0):raise GateError('endpoint_source_mismatch')
    return x['stop_id']


def shape_count(plan,bus,shapes):
    published=fallback=0
    for j in plan['journeys']:
        for leg in j['legs']:
            geo=leg.get('geometry') or {}
            if geo.get('type') not in ('gtfs_shape','stop_sequence_schematic'):raise GateError('bad_geometry_type')
            proof=check_shape(leg,bus,shapes)
            if proof['type']=='published_shape':
                if not (2<=len(geo['path']) and metres(coords(geo['path'][0]),coords(geo['points'][0]))<=101 and metres(coords(geo['path'][-1]),coords(geo['points'][-1]))<=101):
                    raise GateError('shape_endpoint_mismatch')
                published+=1
            else:fallback+=1
    return published,fallback


def independently_rank(plan,deadline,bus):
    """Read actual dated last-stop arrival from SQL, not decision output.

    Existing independent verify_response establishes service calendars, exact
    stop occurrences, dates, transfer timing and geometry before this step.
    This oracle deliberately does not reuse policy._validated/assess, ranking,
    candidate fingerprints or returned recommendation.
    """
    result=[]
    for i,j in enumerate(plan['journeys']):
        legs=j['legs'];last=legs[-1]
        row=bus.execute('SELECT arrival FROM stop_times WHERE trip_id=? AND sequence=? AND stop_id=?',
                        (last['trip_id'],last['to_sequence'],last['to_stop_id'])).fetchone()
        if row is None or type(row[0]) is not int:raise GateError('missing_sql_arrival')
        base=datetime.fromisoformat(last['service_date']+'T00:00:00+05:30')
        arrival=base+timedelta(seconds=row[0])
        if arrival!=datetime.fromisoformat(last['arrival']):raise GateError('sql_arrival_mismatch')
        result.append((arrival,len(legs)-1,i,arrival<=deadline))
    return sorted(result)


def trip_key(leg):
    return (leg['trip_id'],leg['route_id'],leg['service_date'])


def expected(plan,ranked,scenario):
    if not ranked:return None,()
    best=ranked[0][2]
    target=plan['journeys'][best]['legs'][0]
    affected=[]
    for i,j in enumerate(plan['journeys']):
        for leg in j['legs']:
            same_trip=trip_key(leg)==trip_key(target)
            skipped=(target['from_sequence'],target['from_stop_id']) in (
                (leg['from_sequence'],leg['from_stop_id']),(leg['to_sequence'],leg['to_stop_id']))
            if same_trip and (scenario=='exact_cancellation' or scenario=='exact_boarding_skip' and skipped):
                affected.append(i);break
    return next((i for _,_,i,fit in ranked if fit and i not in affected),None),tuple(affected)


def expected_state(ranked,scenario,selected,affected):
    # Derived independently from fixed synthetic semantics and SQL-ranked
    # deadlines; unknown observations do not establish service presence.
    if selected is None:
        return ("confirmed_disruption_no_feasible_alternative"
                if any(fit and i in affected for _,_,i,fit in ranked)
                else "deadline_estimated_missed")
    if ranked[0][2] in affected:
        return "alternative_recommended"
    return "route_observed" if scenario=="route_only" else "live_evidence_unknown"


def descriptor(bus,target):
    row=bus.execute('SELECT route_id,direction_id FROM trips WHERE trip_id=?',(target['trip_id'],)).fetchone()
    if row is None or row!=(target['route_id'],target['direction_id']):raise GateError('trip_descriptor_mismatch')
    first=bus.execute('SELECT departure FROM stop_times WHERE trip_id=? ORDER BY sequence LIMIT 1',(target['trip_id'],)).fetchone()
    if not first or type(first[0]) is not int or first[0]<0:raise GateError('trip_start_missing')
    secs=first[0];hours,rem=divmod(secs,3600);minutes,seconds=divmod(rem,60)
    d={'tripId':target['trip_id'],'routeId':row[0],'startDate':target['service_date'].replace('-',''),
       'startTime':f'{hours:02}:{minutes:02}:{seconds:02}'}
    if row[1] is not None:d['directionId']=row[1]
    return d


def make_fixture(scenario,bus,target,now,version):
    """Ephemeral fictional entities; never source or save real GPS records."""
    if scenario not in SCENARIOS:raise GateError('unknown_fixture')
    stamp=now-5
    pos=[];upd=[]
    exact=descriptor(bus,target)
    def snapshot(rows):return {'header':{'timestamp':stamp,'feedVersion':version,'incrementality':'FULL_DATASET'},'entity':rows}
    def position(desc):
        # Constant fictional coordinate, never a vehicle record.
        return {'id':'synthetic-position','vehicle':{'vehicle':{'id':'synthetic-vehicle'},
                'trip':desc,'timestamp':stamp,'position':{'latitude':17.4,'longitude':78.5}}}
    def cancel(desc,when):
        return {'id':'synthetic-update','tripUpdate':{'timestamp':when,
                    'trip':desc|{'scheduleRelationship':'CANCELED'}}}
    if scenario=='unavailable':return {evidence.POSITIONS:None,evidence.UPDATES:None}
    if scenario=='exact_cancellation':upd=[cancel(exact,stamp)]
    elif scenario=='stale_cancellation':upd=[cancel(exact,now-120)]
    elif scenario=='unrelated_date_cancel':
        day=datetime.strptime(exact['startDate'],'%Y%m%d')-timedelta(days=7)
        upd=[cancel(exact|{'startDate':day.strftime('%Y%m%d')},stamp)]
    elif scenario=='exact_boarding_skip':
        pos=[position(exact)]
        upd=[{'id':'synthetic-update','tripUpdate':{'trip':exact,'timestamp':stamp,
             'vehicle':{'id':'synthetic-vehicle'},'stopTimeUpdate':[{'stopSequence':target['from_sequence'],
                 'stopId':target['from_stop_id'],'scheduleRelationship':'SKIPPED'}]}}]
    elif scenario=='route_only':
        # Different synthetic dated instance of the SAME route (not a claim
        # that it exists or ran), matching no selected exact dated trip.
        pos=[position(exact|{'tripId':'synthetic-unrelated-trip','startDate':
             (datetime.strptime(exact['startDate'],'%Y%m%d')-timedelta(days=7)).strftime('%Y%m%d')})]
    return {evidence.POSITIONS:snapshot(pos),evidence.UPDATES:snapshot(upd)}


def replay(plan,ranked,bus,scenario,now,version):
    target=plan['journeys'][ranked[0][2]]['legs'][0]
    fixtures=make_fixture(scenario,bus,target,now,version)
    calls=[]
    def fetch(url):
        if url not in (evidence.POSITIONS,evidence.UPDATES):raise GateError('unexpected_fixture_endpoint')
        calls.append(url);return deepcopy(fixtures[url])
    engine=evidence.LiveEvidence(fetcher=fetch,clock=lambda:now)
    wrappers=[]
    for ci,j in enumerate(plan['journeys']):
        for li,leg in enumerate(j['legs']):
            single={'legs':[leg],'evidence':plan['evidence'],'transfers':0,'timing_basis':leg['timing_basis'],
                    'route_validity':'static_network_supported'}
            safe=agent._safe_live(engine.check('bus',single,bus,include_freshness=True))
            wrappers.append({'candidate_index':ci,'leg_index':li,'mode':'bus','route_id':leg['route_id'],
                             'static_leg_key':static_leg_key(leg),'evidence':safe})
    actual=policy.assess(plan,wrappers,now,True,include_freshness=True)
    desired,affected=expected(plan,ranked,scenario)
    if actual.get('state')=='invalid_static_scope':raise GateError('decision_scope_mismatch')
    rows=actual.get('candidate_assessments',[])
    disrupted=tuple(i for i,r in enumerate(rows) if r.get('disrupted') is True)
    if (actual.get('recommended_index')!=desired or disrupted!=affected
            or actual.get('state')!=expected_state(ranked,scenario,desired,affected)
            or actual.get('schedule_best_index')!=ranked[0][2] or calls!=[evidence.POSITIONS,evidence.UPDATES]):
        raise GateError('oracle_mismatch')
    if len(rows)!=len(plan['journeys']):raise GateError('decision_scope_mismatch')
    # No positive trip evidence or disruption in wrong-date/stale/unknown/
    # route-only negative controls (and never interpret empty as no service).
    if scenario not in ADVERSE and any(r['live_state'] not in ('unknown','route_observed') for r in rows):
        raise GateError('unexpected_positive_evidence')
    if scenario=='route_only' and rows[ranked[0][2]]['live_state']!='route_observed':
        raise GateError('route_only_not_distinguished')
    if scenario in ADVERSE and not affected:raise GateError('adverse_target_not_bound')
    # Source schedules are not changed by the hypothetical update.
    return {'scenario':scenario,'status':'verified','expected_option':desired+1 if desired is not None else None,
            'actual_option':actual['recommended_index']+1 if actual['recommended_index'] is not None else None,
            'expected_disrupted_candidates':len(affected),'actual_disrupted_candidates':len(disrupted),
            'state':actual['state'],'fixture_source_calls':len(calls),
            'no_false_disruption':scenario in ADVERSE or not disrupted}


def run_case(case,paths):
    if not __debug__:raise GateError('assertions_disabled')
    attempts=[]
    def deny(*a,**kw):
        attempts.append(True);raise GateError('external_or_memory_access')
    depart=datetime.fromisoformat(case['depart_at']);deadline=datetime.fromisoformat(case['arrive_by'])
    now=int((depart-timedelta(minutes=5)).timestamp())
    with TemporaryDirectory(prefix='synthetic-replay-') as work,ExitStack() as stack:
        mem=Path(work)/'never.sqlite3'
        for target in ('socket.socket.connect','socket.socket.connect_ex','socket.getaddrinfo',
                       'transitsense.console.get_json','transitsense.live.get_json','transitsense.evidence.get_json',
                       'transitsense.auto_commutes.save','transitsense.auto_commutes.record'):
            stack.enter_context(patch(target,side_effect=deny))
        bus=stack.enter_context(closing(ro(paths[0])));graph=stack.enter_context(closing(ro(paths[1])));shapes=stack.enter_context(closing(ro(paths[2])))
        svc=ConsoleService(paths[0].parent,mem,walk_dir=paths[1].parent,shape_dir=paths[2].parent,
                           model_factory=deny,live_factory=deny,clock=lambda:depart-timedelta(minutes=5))
        origin,dest=(resolve(svc,case[k],bus) for k in ('origin','destination'))
        t=time.monotonic()
        plan=svc.dispatch('auto-bus-decision',{'origin_id':origin,'destination_id':dest,
                          'depart_at':case['depart_at'],'arrive_by':case['arrive_by'],'live':False})
        duration=round(time.monotonic()-t,3)
        if plan.get('status') not in ('ok','no_route','partial_no_option'):
            raise GateError('schedule_unavailable')
        proof=verify_response(plan,bus,graph,origin,dest,depart,deadline)
        ranked=independently_rank(plan,deadline,bus)
        schedule_choice=next((i for _,_,i,fit in ranked if fit),None)
        if plan.get('recommended_index')!=schedule_choice or plan.get('live_requested') is not False:
            raise GateError('schedule_oracle_mismatch')
        checksum=digest(plan)
        pub,fallback=shape_count(plan,bus,shapes)
        if ranked:
            version=bus.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]
            records=[replay(plan,ranked,bus,s,now,version) for s in SCENARIOS]
        else:
            records=[{'scenario':s,'status':'not_run_no_candidate','fixture_source_calls':0} for s in SCENARIOS]
        if checksum!=digest(plan) or attempts or mem.exists() or svc._source_cache:
            raise GateError('offline_or_readonly_invariant_failed')
        return {'case':case['case'],'cohort':case['cohort'],'status':'ok' if ranked else plan['status'],
                'schedule_options':len(ranked),'schedule_deadline_fit_options':sum(fit for *_,fit in ranked),
                'schedule_recommended_option':schedule_choice+1 if schedule_choice is not None else None,
                'schedule_elapsed_seconds':duration,'search_partial':proof['search_truncated'],
                'verified_gtfs_legs':sum(len(j['legs']) for j in plan['journeys']),
                'directed_walk_edge_occurrences':proof['directed_edge_occurrences'],
                'published_shape_legs':pub,'indexed_stops_only_legs':fallback,
                'schedule_unchanged':True,'scenarios':records}


def count(x,limit):
    if type(x) is not int or not 0<=x<=limit:raise GateError('bad_count')
    return x


def validate_row(r,c):
    """Strict allowlist; a child stdout blob cannot introduce source IDs."""
    if type(r) is not dict or r.get('case')!=c['case'] or r.get('cohort')!=c['cohort']:
        raise GateError('case_scope_mismatch')
    common={'case','cohort','status'}
    if r.get('status') in ('verification_failed','timeout'):
        if set(r)!=common:raise GateError('bad_row')
        return r
    if set(r)!=common|{'schedule_options','schedule_deadline_fit_options','schedule_recommended_option',
       'schedule_elapsed_seconds','search_partial','verified_gtfs_legs','directed_walk_edge_occurrences',
       'published_shape_legs','indexed_stops_only_legs','schedule_unchanged','scenarios'}:
        raise GateError('bad_row')
    n=count(r['schedule_options'],3)
    fit=count(r['schedule_deadline_fit_options'],n)
    rec=r['schedule_recommended_option']
    if (n>0)!=(r['status']=='ok') or r['status'] not in ('ok','no_route','partial_no_option'):
        raise GateError('bad_status')
    if (fit>0)!=(rec is not None) or rec is not None and count(rec,n)<1:raise GateError('bad_option')
    if type(r['search_partial']) is not bool or r['schedule_unchanged'] is not True:
        raise GateError('bad_invariant')
    if r['status']=='partial_no_option' and r['search_partial'] is not True:raise GateError('bad_status')
    legs=count(r['verified_gtfs_legs'],6)
    if not n<=legs<=2*n or legs!=count(r['published_shape_legs'],6)+count(r['indexed_stops_only_legs'],6):
        raise GateError('bad_leg_count')
    count(r['directed_walk_edge_occurrences'],100_000)
    elapsed=r['schedule_elapsed_seconds']
    if type(elapsed) not in (int,float) or not math.isfinite(elapsed) or not 0<=elapsed<=CASE_TIMEOUT:
        raise GateError('bad_elapsed')
    records=r['scenarios']
    if type(records) is not list or tuple(x.get('scenario') for x in records)!=SCENARIOS:raise GateError('bad_scenarios')
    for row in records:
        if not n:
            if row!={'scenario':row['scenario'],'status':'not_run_no_candidate','fixture_source_calls':0}:raise GateError('bad_negative')
            continue
        if set(row)!={'scenario','status','expected_option','actual_option','expected_disrupted_candidates',
                      'actual_disrupted_candidates','state','fixture_source_calls','no_false_disruption'} or row['status']!='verified':
            raise GateError('bad_scenario')
        e,a=row['expected_option'],row['actual_option']
        if e!=a or e is not None and count(e,n)<1 or a is not None and count(a,n)<1:raise GateError('bad_option')
        expected_n=count(row['expected_disrupted_candidates'],n);actual_n=count(row['actual_disrupted_candidates'],n)
        if expected_n!=actual_n or row['no_false_disruption'] is not True or count(row['fixture_source_calls'],2)!=2:
            raise GateError('bad_disruption')
        if row['state'] not in ('confirmed_disruption_no_feasible_alternative','deadline_estimated_missed','alternative_recommended','route_observed','live_evidence_unknown'):raise GateError('bad_state')
        if (row['scenario'] in ADVERSE)!=(actual_n>0):raise GateError('bad_disruption')
    return r


class ReplayTests(unittest.TestCase):
    def test_shared_trip_cancellation_vs_exact_endpoint_skip(self):
        def leg(t,s,z,ss,zz):
            return {'trip_id':t,'route_id':'fixture','service_date':'2026-12-25',
                    'from_stop_id':s,'to_stop_id':z,'from_sequence':ss,'to_sequence':zz}
        target=leg('T','O','D',1,5);same=leg('T','X','Z',2,4)
        unrelated=leg('U','O','D',1,5)
        plan={'journeys':[{'legs':[target]},{'legs':[same]},{'legs':[unrelated]}]}
        rank=[(BASE+timedelta(minutes=i),0,i,True) for i in range(3)]
        self.assertEqual(expected(plan,rank,'exact_cancellation'),(2,(0,1)))
        self.assertEqual(expected(plan,rank,'exact_boarding_skip'),(1,(0,)))
        self.assertEqual(expected(plan,rank,'route_only'),(0,()))
        rank=[(dt,t,i,False) for dt,t,i,_ in rank]
        self.assertEqual(expected(plan,rank,'exact_cancellation'),(None,(0,1)))
        self.assertEqual(expected_state(rank,'exact_cancellation',None,(0,1)),'deadline_estimated_missed')
        rank=[(dt,t,i,i==0) for dt,t,i,_ in rank]
        self.assertEqual(expected_state(rank,'exact_cancellation',None,(0,1)),'confirmed_disruption_no_feasible_alternative')

    def test_actual_local_fixture_all_seven_synthetic_events(self):
        with TemporaryDirectory() as d:
            root=Path(d)/'fixture';fixture(root)
            shapes=root/'shapes';shapes.mkdir()
            with closing(sqlite3.connect(shapes/'bus-shapes.sqlite3')) as c, c:c.execute('CREATE TABLE marker(x)')
            paths=paths_for(root,root/'walk',shapes)
            svc=ConsoleService(root,root/'absent.sqlite3',walk_dir=root/'walk',shape_dir=shapes)
            def endpoint(name):
                row=next(x for x in svc.dispatch('point-catalog',{'query':name,'limit':20})['candidates']
                         if x['name']==name and x['entry_type']=='indexed_bus_stop')
                return {k:row[k] for k in ('name','kind','entry_type','coordinate_basis')}|{'resolved_endpoint_sha256':digest(row)}
            c={'case':'E02','cohort':'fixture','origin':endpoint(FIX_IDS[0]),'destination':endpoint(FIX_IDS[-1]),
               'depart_at':BASE.isoformat(),'arrive_by':(BASE+timedelta(hours=4)).isoformat()}
            r=validate_row(run_case(c,paths),c)
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual(len(r['scenarios']),7)
            self.assertEqual([s['fixture_source_calls'] for s in r['scenarios']],[2]*7)
            self.assertEqual(sum(s['actual_disrupted_candidates'] for s in r['scenarios'] if s['scenario'] not in ADVERSE),0)
            self.assertEqual(r['published_shape_legs'],0)
            self.assertGreater(r['indexed_stops_only_legs'],0)
            self.assertFalse((root/'absent.sqlite3').exists())
            self.assertNotIn('PRIVATE-',json.dumps(r))
            # Fault-injected wrong recommendation must not be accepted even
            # if it came from the trusted policy path.
            bad=deepcopy(r);bad['scenarios'][1]['actual_option']=0
            with self.assertRaises(GateError):validate_row(bad,c)

    def test_no_candidate_not_simulated_and_scope_fails_closed(self):
        c={'case':'synthetic','cohort':'fixture'}
        row={'case':c['case'],'cohort':c['cohort'],'status':'partial_no_option',
            'schedule_options':0,'schedule_deadline_fit_options':0,'schedule_recommended_option':None,
            'schedule_elapsed_seconds':0.1,'search_partial':True,'verified_gtfs_legs':0,
            'directed_walk_edge_occurrences':0,'published_shape_legs':0,'indexed_stops_only_legs':0,
            'schedule_unchanged':True,'scenarios':[{'scenario':s,'status':'not_run_no_candidate','fixture_source_calls':0} for s in SCENARIOS]}
        self.assertEqual(validate_row(row,c),row)
        for changed in (row|{'coordinates':[]},row|{'schedule_options':1},row|{'scenarios':[]},row|{'search_partial':False}):
            with self.assertRaises(GateError):validate_row(changed,c)


if __name__ == "__main__":
    unittest.main()
