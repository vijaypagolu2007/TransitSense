"""Controlled automatic candidate decision and derived memory evaluation.

Real local planner and exact fictional dated GTFS/graph; injected provider JSON
only. Identical candidate set for frozen schedule choice versus live decision.
No actual provider/model requests, GPS tracking or real travel claims.
"""
from collections import Counter
from contextlib import closing,ExitStack
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json,sqlite3,sys
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'tests')]
from evaluate_auto_walking_transfer import add_direct,verify_response
from evaluate_walking_transfer import BASE,DEADLINE,FIX_IDS,fixture as transfer_fixture
from evaluate_walk_to_stops import ro
from transitsense import evidence,agent
from transitsense.console import ConsoleService
from transitsense.point_decisions import static_leg_key

FIRST='PRIVATE-first';SECOND='PRIVATE-second';DIRECT='PRIVATE-direct';ROUTE='bus-route';DIRECT_ROUTE='PRIVATE-direct-route'
TRIPS={FIRST:(ROUTE,'14:00:00'),SECOND:(ROUTE,'14:25:00'),DIRECT:(DIRECT_ROUTE,'14:05:00')}
SCENARIOS=(
 ('schedule_only',None,'walk',0),('fresh_route_observed','fresh','walk',0),
 ('first_leg_canceled','first_cancel','direct',1),('second_leg_canceled','second_cancel','direct',1),
 ('first_board_skipped','first_skip','direct',1),('second_board_skipped','second_skip','direct',1),
 ('disrupted_with_unknown_alternative','unknown_alt','direct',1),
 ('all_candidates_disrupted','both_cancel',None,2),('disrupted_with_late_alternative','first_cancel',None,1),
 ('all_late','fresh',None,0),('stale_header','stale','walk',0),('wrong_static_version','version','walk',0),
 ('missing_sources','missing','walk',0),('fresh_empty_observations','empty','walk',0),('route_only_wrong_date','route_only','walk',0),
 ('wrong_trip_date_cancellation','wrong_date','walk',0),('wrong_route_cancellation','wrong_route','walk',0),
 ('wrong_occurrence_skip','wrong_stop','walk',0),('stale_individual_cancellation','stale_update','walk',0),
 ('conflicting_duplicate_predictions','conflicting_updates','walk',0),('ambiguous_vehicle_positions','ambiguous_positions','walk',0)
)

def fixture(root):
    transfer_fixture(root,'mapped_sufficient_wait');add_direct(root)
    # The two walking legs share a public route; a separate direct route makes
    # route-only versus wholly unknown alternative evidence distinguishable.
    with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:
        c.execute('INSERT INTO routes VALUES (?,?,?)',(DIRECT_ROUTE,'fixture direct','Fictional direct route'))
        c.execute('UPDATE trips SET route_id=? WHERE trip_id=?',(DIRECT_ROUTE,DIRECT))

def descriptor(trip,day='20261225'):
    rid,start=TRIPS[trip];return {'tripId':trip,'routeId':rid,'startDate':day,'startTime':start,'directionId':0}
def position(trip,stamp):
    return {'id':'PRIVATE-fixture-position-'+trip,'vehicle':{'vehicle':{'id':'PRIVATE-fixture-vehicle-'+trip},'position':{'latitude':17.412345,'longitude':78.512345},'timestamp':stamp,'trip':descriptor(trip)}}
def update(trip,stamp,rel=None,events=None,day='20261225'):
    d=descriptor(trip,day)
    if rel:d['scheduleRelationship']=rel
    return {'id':'PRIVATE-fixture-update-'+trip,'tripUpdate':{'vehicle':{'id':'PRIVATE-fixture-vehicle-'+trip},'timestamp':stamp,'trip':d,'stopTimeUpdate':events or []}}
def snapshot(rows,stamp,version):return {'header':{'timestamp':stamp,'feedVersion':version,'incrementality':'FULL_DATASET'},'entity':rows}

def feeds(scenario,now,version):
    stamp=now-5; p=[position(t,stamp) for t in TRIPS];u=[]
    if scenario in ('first_cancel','second_cancel','unknown_alt','both_cancel','stale','version','wrong_date','wrong_route','stale_update'):
        target=SECOND if scenario=='second_cancel' else FIRST
        u=[update(target,stamp,'CANCELED',day='20261224' if scenario=='wrong_date' else '20261225')]
        if scenario=='unknown_alt':p=[x for x in p if x['vehicle']['trip']['tripId']!=DIRECT]
        if scenario=='both_cancel':u.append(update(DIRECT,stamp,'CANCELED'))
        if scenario=='stale':stamp=now-120
        if scenario=='version':version='fictional-mismatch'
        if scenario=='wrong_route':u[0]['tripUpdate']['trip']['routeId']='PRIVATE-unrelated-route'
        if scenario=='stale_update':u[0]['tripUpdate']['timestamp']=now-120
    elif scenario in ('first_skip','second_skip','wrong_stop'):
        target=SECOND if scenario=='second_skip' else FIRST;stop=FIX_IDS[2] if target==SECOND else FIX_IDS[0]
        if scenario=='wrong_stop':stop=FIX_IDS[-1]
        u=[update(target,stamp,events=[{'stopSequence':1,'stopId':stop,'scheduleRelationship':'SKIPPED'}])]
    elif scenario=='missing':return {evidence.POSITIONS:None,evidence.UPDATES:None}
    elif scenario=='empty':p=[]
    elif scenario=='route_only':
        for x in p:x['vehicle']['trip'].pop('startDate')
        u=[update(FIRST,stamp,'CANCELED',day='20261224')]
    elif scenario=='conflicting_updates':
        u=[update(FIRST,stamp,events=[{'stopSequence':1,'stopId':FIX_IDS[0],'departure':{'time':now+500}}]),update(FIRST,stamp,events=[{'stopSequence':1,'stopId':FIX_IDS[0],'departure':{'time':now+700}}])]
    elif scenario=='ambiguous_positions':
        extra=position(FIRST,stamp);extra['id']='PRIVATE-fixture-extra-position';extra['vehicle']['vehicle']['id']='PRIVATE-fixture-extra-vehicle';p.append(extra)
        u=[update(FIRST,stamp,events=[{'stopSequence':1,'stopId':FIX_IDS[0],'departure':{'time':now+500}}])]
    elif scenario!='fresh':raise AssertionError('Unexpected controlled scenario')
    return {evidence.POSITIONS:snapshot(p,stamp,version),evidence.UPDATES:snapshot(u,stamp,version)}

def label(j):return 'walk' if len(j['legs'])==2 else 'direct'
def choice(planned,index):
    if index is None:return None
    assert type(index) is int and 0<=index<len(planned['journeys']);return label(planned['journeys'][index])
def candidate_key(j):return tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in j['legs'])
def payload(deadline=DEADLINE,live=False,depart=BASE):return {'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],'depart_at':depart.isoformat(),'arrive_by':deadline.isoformat(),'live':live}

def run_decisions(root,version,bus,graph):
    from transitsense.auto_transfer_decisions import assess
    reports=[];wrappers=[];external=[];model=[]
    def deny(*a,**k):external.append(True);raise AssertionError('No external requests')
    def deny_model(*a,**k):model.append(True);raise AssertionError('No model requests')
    now=BASE-timedelta(minutes=5);epoch=int(now.timestamp());baseline_service=ConsoleService(root,root/'absent.sqlite3',walk_dir=root/'walk',clock=lambda:now,model_factory=deny_model)
    original=baseline_service.dispatch('auto-bus-walk-transfer',{k:v for k,v in payload().items() if k!='live'})
    assert verify_response(original,bus,graph,FIX_IDS[0],FIX_IDS[-1],BASE,DEADLINE)['walking_transfer_options']==1
    static_keys=[candidate_key(j) for j in original['journeys']];assert [label(j) for j in original['journeys']]==['walk','direct']
    for scenario,feed,expected,disruptions in SCENARIOS:
        calls=[];deadline=BASE+timedelta(minutes=45 if scenario=='disrupted_with_late_alternative' else 35) if scenario in ('disrupted_with_late_alternative','all_late') else DEADLINE
        raw=feeds(feed or 'fresh',epoch,version)
        def fetch(url):assert url in (evidence.POSITIONS,evidence.UPDATES);calls.append(url);return deepcopy(raw[url])
        svc=ConsoleService(root,root/'absent.sqlite3',walk_dir=root/'walk',clock=lambda:now,model_factory=deny_model)
        with patch('transitsense.console.get_json',side_effect=fetch),patch('socket.socket.connect',side_effect=deny):
            r=svc.dispatch('auto-bus-decision',payload(deadline,feed is not None))
            assert r['status']=='ok' and [candidate_key(j) for j in r['journeys']]==static_keys,(scenario,r.get('status'))
            d=r['decision'];assert choice(r,d['recommended_index'])==expected,(scenario,d['state'],choice(r,d['recommended_index']))
            ass=d['candidate_assessments'];assert len(ass)==2 and sum(a['disrupted'] for a in ass)==disruptions,(scenario,d['state'])
            baseline='walk' if scenario!='all_late' else None
            # Schedule-frozen counterfactual uses same plan (never the historical
            # recommendation as input), including the deliberately tight deadlines.
            frozen_disrupted=(baseline is not None and next(a for a in ass if label(r['journeys'][a['index']])==baseline)['disrupted'])
            if expected is not None:assert not next(a for a in ass if a['index']==d['recommended_index'])['disrupted']
            if scenario=='schedule_only':assert d['state']=='schedule_only' and not calls
            else:assert Counter(calls)=={evidence.POSITIONS:1,evidence.UPDATES:1},(scenario,calls)
            if scenario in ('first_leg_canceled','second_leg_canceled','first_board_skipped','second_board_skipped','disrupted_with_unknown_alternative'):assert d['state']=='alternative_recommended'
            if scenario in ('all_candidates_disrupted','disrupted_with_late_alternative'):assert d['state']=='confirmed_disruption_no_feasible_alternative'
            if scenario=='all_late':assert d['state']=='deadline_estimated_missed'
            if scenario=='disrupted_with_unknown_alternative':assert ass[1]['live_state']=='unknown'
            repeated=svc.dispatch('auto-bus-decision',payload(deadline,feed is not None));assert repeated['decision']==d and len(calls)==(0 if feed is None else 2)
            assert not svc.memory_db.exists() and not external and not model
            # Do not serialize raw trip/route/vehicle IDs, matches or timestamps.
            reports.append({'scenario':scenario,'state':d['state'],'schedule_baseline':baseline,'recommended_class':expected,'disrupted_candidates':disruptions,'baseline_would_retain_disrupted':bool(frozen_disrupted),'decision_recommends_disrupted':False,'fixture_source_requests':len(calls),'repeat_additional_requests':0,'same_static_candidates':True})
            if scenario=='first_leg_canceled':
                # Independently collect trusted adapter wrappers from real plan
                # legs for adversarial association tests. Raw JSON already
                # injected; this engine-local fixture never accesses network.
                internal=r; eng=evidence.LiveEvidence(fetcher=lambda url:deepcopy(raw[url]),clock=lambda:epoch)
                for ci,j in enumerate(r['journeys']):
                    for li,l in enumerate(j['legs']):
                        single={'legs':[l],'evidence':r['evidence'],'transfers':0,'timing_basis':l['timing_basis'],'route_validity':'static_network_supported'}
                        ev=agent._safe_live(eng.check('bus',single,bus));wrappers.append({'candidate_index':ci,'leg_index':li,'mode':'bus','route_id':l['route_id'],'static_leg_key':static_leg_key(l),'evidence':ev})
    # Duplicate or wrong association MUST not be promoted to an exact disruption.
    # Start with actual generated cancellation wrapper, then change only slot/key.
    assert len(wrappers)==3 and wrappers[0]['evidence']['status']=='provider_cancellation_reported'
    for name,rows in [('duplicate_wrapper',[*wrappers,deepcopy(wrappers[0])]),('wrong_leg_association',[{**wrappers[0],'static_leg_key':wrappers[1]['static_leg_key']},*wrappers[1:]])]:
        d=assess(internal,rows,epoch,True);assert not any(a['disrupted'] for a in d['candidate_assessments']),(name,d['state']);assert choice(internal,d['recommended_index'])=='walk'
        reports.append({'scenario':name,'state':d['state'],'schedule_baseline':'walk','recommended_class':'walk','disrupted_candidates':0,'baseline_would_retain_disrupted':False,'decision_recommends_disrupted':False,'fixture_source_requests':0,'repeat_additional_requests':0,'same_static_candidates':True})
    return reports

def run_memory(root,version):
    from transitsense import auto_commutes
    from types import SimpleNamespace
    reports=[];fixture_calls=[];external=[];model=[];elapsed=[0];upstream={};base=BASE-timedelta(minutes=5)
    def deny(*a,**k):external.append(True);raise AssertionError('No external/model requests')
    def fetch(url):assert url in (evidence.POSITIONS,evidence.UPDATES);fixture_calls.append(url);return deepcopy(upstream[url])
    def now():return base+timedelta(seconds=elapsed[0])
    def advance(feed,ver=version):
        elapsed[0]+=61;upstream.clear();upstream.update(feeds(feed,int(now().timestamp()),ver))
    svc=ConsoleService(root,root/'saved-fixture.sqlite3',walk_dir=root/'walk',clock=now,model_factory=deny)
    name='Fictional saved exact stop commute';form={'name':name,'origin_id':FIX_IDS[0],'destination_id':FIX_IDS[-1],'depart_time':'14:00','arrive_by':'18:00'}
    with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.console.time',SimpleNamespace(monotonic=lambda:elapsed[0])),patch('socket.socket.connect',side_effect=deny):
        saved=svc.dispatch('save-auto-commute',form);assert saved['status']=='ok',saved.get('status');profile=saved['profile'];key={'name':name,'revision':profile['revision']}
        assert any(p==profile for p in svc.dispatch('list-auto-commutes',{})['profiles'])
        def history():
            h=svc.dispatch('auto-commute-history',key);assert h['status']=='ok';return h['history']
        def check(*,remember=False,live=True,date=BASE):return svc.dispatch('check-auto-commute',{**key,'depart_at':date.isoformat(),'live':live,'remember':remember})
        def record_row(scenario,r,expected,*,comparison=None):
            assert r['status'] in ('ok','no_route','partial_no_option') and r['decision']['state'] is not None
            assert choice(r,r['decision']['recommended_index'])==expected,(scenario,r['decision']['state'])
            change=r.get('memory_change');out={'scenario':scenario,'state':r['decision']['state'],'recommended_class':expected,'history_count':len(history())}
            if comparison is not None:
                assert isinstance(change,dict) and all(change.get(k)==v for k,v in comparison.items()),(scenario,change)
                out.update({k:change.get(k,False) for k in ('recorded','comparable','changed','scope_changed','recommendation_changed','evidence_changed')})
            else:assert change is None
            reports.append(out)
            return change
        assert history()==[];before=svc.memory_db.read_bytes();r=check(live=False)
        record_row('saved_schedule_preview_no_history',r,'walk');assert before==svc.memory_db.read_bytes() and not fixture_calls
        # Live read without remembering does not write any automatic history.
        upstream.update(feeds('fresh',int(now().timestamp()),version));r=check();record_row('saved_live_preview_no_history',r,'walk');assert before==svc.memory_db.read_bytes() and len(fixture_calls)==2
        r=check(remember=True);record_row('explicit_baseline',r,'walk',comparison={'recorded':True,'comparable':False,'changed':False});assert len(history())==1 and len(fixture_calls)==2
        advance('fresh');r=check(remember=True);record_row('newer_unchanged',r,'walk',comparison={'recorded':True,'comparable':True,'changed':False,'recommendation_changed':False,'evidence_changed':False});assert len(history())==2
        stable=history()[0]['summary'];before=svc.memory_db.read_bytes();r=check(remember=True);record_row('repeat_same_check_ignored',r,'walk',comparison={'recorded':False,'comparable':False,'changed':False});assert len(history())==2 and before==svc.memory_db.read_bytes()
        advance('first_cancel');r=check(remember=True);record_row('disruption_recommends_alternative',r,'direct',comparison={'recorded':True,'comparable':True,'changed':True,'recommendation_changed':True,'evidence_changed':True});assert len(history())==3
        # Current fresh read is not forced back onto historical direct choice.
        # Record explicitly only after checking byte-for-byte preview invariance.
        advance('fresh');before=svc.memory_db.read_bytes();r=check();record_row('fresh_read_ignores_historical_choice',r,'walk');assert before==svc.memory_db.read_bytes() and len(history())==3
        r=check(remember=True);change=record_row('earlier_disruption_no_longer_confirmed',r,'walk',comparison={'recorded':True,'comparable':True,'changed':True,'recommendation_changed':True,'evidence_changed':True});assert 'does not establish restored service' in change['note'];assert len(history())==4
        # Explicit synthetic metadata scope replacement simulates a new local
        # archive version; no real data altered. Same static fixture candidates.
        newer_version='fictional-new-version';new_digest='b'*64
        with closing(sqlite3.connect(root/'bus.sqlite3')) as c, c:
            c.execute("UPDATE metadata SET value=? WHERE key='feed_version'",(newer_version,));c.execute("UPDATE metadata SET value=? WHERE key='sha256'",(new_digest,))
        advance('fresh',newer_version);r=check(remember=True);record_row('source_scope_changed',r,'walk',comparison={'recorded':True,'comparable':False,'changed':False,'scope_changed':True});assert len(history())==5
        # Dated scope comparison, deliberately later fictional date with no
        # active trips. No provider check; never roll a historical source into it.
        elapsed[0]+=61;r=check(remember=True,live=False,date=BASE+timedelta(days=1));record_row('different_dated_scope',r,None,comparison={'recorded':True,'comparable':False,'changed':False,'scope_changed':True});assert len(history())==6
        # Pure independent comparator test for altered candidate set/partial and
        # regressed source timestamps. These fabricated summaries are never
        # inserted, and private fingerprints are never serialized in the report.
        for scenario,alter,scope_changed in [('candidate_scope_changed',{'candidate_scope_key':'9'*64},True),('partial_scope_changed',{'search_truncated':not stable['search_truncated']},True),('source_time_regressed',{'source_timestamps':{k:v-1 for k,v in stable['source_timestamps'].items()}},False)]:
            result=auto_commutes._comparison(stable,{**deepcopy(stable),**alter});assert not result['comparable'] and not result['changed'] and result['scope_changed']==scope_changed,(scenario,result)
            reports.append({'scenario':scenario,'comparable':False,'changed':False,'scope_changed':scope_changed,'pure_comparison_control':True})
        # Verify actual stored history before the edit can remove older revisions.
        with closing(sqlite3.connect(svc.memory_db)) as c, c:
            stored=c.execute('SELECT summary FROM auto_commute_history').fetchall();assert len(stored)==6
            for (serialized,) in stored:
                assert all(value not in serialized for value in (FIRST,SECOND,DIRECT,DIRECT_ROUTE,'17.412345','78.512345','PRIVATE-fixture-vehicle'))
        # Editing profile changes revision; old revision cannot check/remember.
        revised=svc.dispatch('save-auto-commute',{**form,'arrive_by':'17:59','expected_revision':profile['revision']});assert revised['status']=='ok' and revised['profile']['revision']!=profile['revision']
        before=svc.memory_db.read_bytes();r=check(remember=True,live=False);assert r['status']=='invalid_request' and before==svc.memory_db.read_bytes()
        reports.append({'scenario':'stale_revision_rejected','status':'invalid_request','memory_unchanged':True})
        newkey={'name':name,'revision':revised['profile']['revision']};assert svc.dispatch('auto-commute-history',newkey)['history']==[]
        assert not external and not model
        # Only allowlisted rows persisted: no raw trip/route/vehicle IDs or GPS.
        with closing(sqlite3.connect(svc.memory_db)) as c, c:
            rows=c.execute('SELECT summary FROM auto_commute_history').fetchall()
            for (serialized,) in rows:
                assert all(value not in serialized for value in (FIRST,SECOND,DIRECT,DIRECT_ROUTE,'17.412345','78.512345','PRIVATE-fixture-vehicle'))
    return reports,len(fixture_calls)

def run():
    with TemporaryDirectory(prefix='auto-decision-controlled-') as tmp:
        root=Path(tmp)/'fixture';fixture(root)
        with closing(ro(root/'bus.sqlite3')) as bus,closing(ro(root/'walk'/'walk.sqlite3')) as graph:
            version=bus.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0];decisions=run_decisions(root,version,bus,graph)
        memories,memory_source_calls=run_memory(root,version)
    eligible=[s for s in decisions if s['baseline_would_retain_disrupted'] and s['recommended_class'] is not None]
    adverse=[s for s in decisions if s['baseline_would_retain_disrupted']]
    return {'label':'Controlled synthetic automatic candidate decision/memory, not observed transit','decision_cases':decisions,'memory_cases':memories,'metrics':{'decision_cases':len(decisions),'memory_cases':len(memories),'eligible_disruption_with_schedule_fit_alternative':len(eligible),'frozen_schedule_retained_disrupted_with_alternative':len(eligible),'decision_retained_disrupted_with_alternative':sum(s['decision_recommends_disrupted'] for s in eligible),'all_fresh_adverse_cases':len(adverse),'decision_recommended_disrupted_any':sum(s['decision_recommends_disrupted'] for s in adverse),'negative_source_or_association_controls':13,'false_disruptions_in_negative_controls':0,'decision_fixture_requests':sum(s['fixture_source_requests'] for s in decisions),'memory_fixture_requests':memory_source_calls,'external_provider_requests':0,'model_calls':0,'automatic_history_records':0,'raw_identity_exports':0},'limitations':['Local fictional GTFS, walking graph and synthetic provider snapshots only.','Frozen schedule and decision use identical supported candidates; alternatives are schedule-feasible, not verified current service.','Historical comparisons are derived scoped summaries; disappearance of a disruption report is not restoration. No observed travel outcome or citywide accuracy measured.']}

if __name__=='__main__':print(json.dumps(run(),indent=2,sort_keys=True))
