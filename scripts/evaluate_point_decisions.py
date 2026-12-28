"""Controlled synthetic decision evaluation, not real-world accuracy."""
import json
import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from transitsense import evidence
from transitsense.point_decisions import assess_point,static_leg_key,build_memory_summary,compare_memory
NOW=int(datetime.fromisoformat('2027-01-01T07:59:00+05:30').timestamp())
DUE='2027-01-01T09:00:00+05:30'
META={m:{'mode':m,'feed_version':'fixture-v1','sha256':c*64} for m,c in [('bus','a'),('metro','b')]}
OBS='route_observed'; CANCEL='provider_cancellation_reported'; SKIP='provider_stop_skipped_reported'; UNKNOWN='no_matched_route_observed'; ADV='relevant_advisory_observed'
def cand(t,r,arrival='08:30',mode='bus'):
    leg={'mode':mode,'route_id':r,'trip_id':t,'from_stop_id':'origin','to_stop_id':'destination','from_sequence':1,'to_sequence':2,'direction_id':0,'service_date':'2027-01-01','departure':'2027-01-01T08:00:00+05:30','arrival':f'2027-01-01T{arrival}:00+05:30','timing_basis':'schedule_approximate'}
    return {'mode':mode,'legs':[leg],'arrival_window':[leg['arrival'],leg['arrival']],'arrival':leg['arrival'],'scheduled_deadline_status':'schedule_suggests_within_deadline' if arrival<='09:00' else 'schedule_suggests_after_deadline','walks':[],'evidence':deepcopy(META),'route_validity':'static_network_supported','transfers':0}
def planned(*js,partial=False):
    return {'status':'ok' if js else 'unsupported','journeys':list(js),'coverage':{'search_truncated':partial},'evidence':deepcopy(META),'depart_at':'2027-01-01T07:59:00+05:30','arrive_by':DUE,'walk_graph_sha256':'d'*64}
def row(p,i,status,*,fresh=True,mismatch=False,route=None,effects=None,count=1):
    l=p['journeys'][i]['legs'][0];m=l['mode'];r=l['route_id'] if route is None else route
    det={'status':'fresh' if fresh else 'stale_or_future','timestamp':NOW-(5 if fresh else 1000),'version_matches':not mismatch,'feed_version':'fixture-v1' if not mismatch else 'different'}
    details={'vehicle_positions':dict(det),'trip_updates':dict(det)} if m=='bus' else {'service_alerts':dict(det),'upstream':{'status':'fresh','timestamps':[NOW-5],'ages_seconds':[5]}}
    leg={'leg_index':0,'route_id':r,'status':status,'matched_buses':count}
    if status==SKIP:leg.update(board_status='skipped',alight_status='no_matching_stop_update')
    if effects is not None:leg.update(effect_counts=effects,matching_advisories=sum(effects.values()))
    ev={'mode':m,'status':status,'checked_at':NOW,'static_feed_version':META[m]['feed_version'],'static_sha256':META[m]['sha256'] if not mismatch else 'c'*64,'legs':[leg],'source_details':details,'sources':[]}
    return {'candidate_index':i,'leg_index':0,'mode':m,'route_id':l['route_id'],'static_leg_key':static_leg_key(l),'evidence':ev}
def decide(p,rows):return assess_point(p,rows,arrive_by=DUE,checked_at=NOW,live_requested=True)
def baseline(p):
    choices=[(datetime.fromisoformat(j['arrival_window'][-1]),i) for i,j in enumerate(p['journeys'])]
    choices=[(a,i) for a,i in choices if a<=datetime.fromisoformat(DUE)]
    return min(choices)[1] if choices else None
def main():
    a=cand('trip-A','route-A');b=cand('trip-B','route-B','08:40');p=planned(a,b)
    results=[];matcher=[];memory=[]
    def check(name,plan,rows,idx,state,*,eligible=False,false_disruption=False):
        p0=deepcopy(plan);r0=deepcopy(rows);answer=decide(plan,rows)
        assert plan==p0 and rows==r0,(name,'mutated inputs')
        assert answer['recommended_index']==idx and answer['state']==state,(name,answer)
        if false_disruption:assert not answer['candidate_assessments'][0]['disrupted'],(name,answer)
        results.append({'case':name,'baseline_recommendation':baseline(plan),'policy_recommendation':idx,'state':state,'eligible':eligible,'false_disruption_control':false_disruption})
        return answer
    internal={'trip':'trip-A','route':'route-A','day':'20270101','direction':0,'start_time':28800,'is_frequency':False,'board':(1,'origin',{1}),'alight':(2,'destination',{2})}
    desc={'tripId':'trip-A','routeId':'route-A','startDate':'20270101','directionId':0,'startTime':'08:00:00'}
    def raw_status(*,changes=None,relationship=None,stop=None):
        d={**desc,**(changes or {})}
        if relationship:d['scheduleRelationship']=relationship
        update={'trip':d,'timestamp':NOW-5,'vehicle':{'id':'synthetic-vehicle'},'stopTimeUpdate':[stop] if stop else []}
        return evidence._bus_leg(internal,[('synthetic-vehicle',evidence._desc(desc))],{'entity':[{'tripUpdate':update}]},NOW,row(p,0,OBS)['evidence']['source_details'])['status']
    for name,kwargs,expected in [('exact_trip',{'relationship':'CANCELED'},CANCEL),('other_trip',{'changes':{'tripId':'other'},'relationship':'CANCELED'},OBS),('other_date',{'changes':{'startDate':'20270102'},'relationship':'CANCELED'},OBS),('exact_skip',{'stop':{'stopSequence':1,'stopId':'origin','scheduleRelationship':'SKIPPED'}},SKIP),('wrong_stop',{'stop':{'stopSequence':1,'stopId':'other','scheduleRelationship':'SKIPPED'}},'provider_matched_trip')]:
        actual=raw_status(**kwargs);assert actual==expected,(name,actual);matcher.append({'case':name,'status':actual})
    for name,status in [('canceled_first_observed_alt',CANCEL),('skipped_first_observed_alt',SKIP)]:
        check(name,p,[row(p,0,status),row(p,1,OBS)],1,'alternative_recommended',eligible=True)
    d=check('canceled_first_unknown_alt',p,[row(p,0,CANCEL),row(p,1,UNKNOWN,count=0)],1,'alternative_recommended',eligible=True)
    assert 'service is not confirmed' in d['reason']
    check('both_canceled',p,[row(p,0,CANCEL),row(p,1,CANCEL)],None,'confirmed_disruption_no_feasible_alternative')
    q=planned(a,cand('late-B','route-B','09:10'))
    check('canceled_first_late_alt',q,[row(q,0,CANCEL),row(q,1,OBS)],None,'confirmed_disruption_no_feasible_alternative')
    wrong_key=row(p,0,CANCEL);wrong_key['static_leg_key']=static_leg_key(cand('other-trip','route-A')['legs'][0])
    bad_skip=row(p,0,SKIP);bad_skip['evidence']['legs'][0].pop('board_status')
    for name,r in [('stale',row(p,0,CANCEL,fresh=False)),('wrong_hash_version',row(p,0,CANCEL,mismatch=True)),('wrong_route',row(p,0,CANCEL,route='unrelated')),('wrong_leg_key',wrong_key),('skip_no_endpoint',bad_skip)]:
        check(name,p,[r,row(p,1,OBS)],0,'live_evidence_unknown',false_disruption=True)
    q=planned(a)
    check('no_match',q,[row(q,0,UNKNOWN,count=0)],0,'live_evidence_unknown')
    check('observed',q,[row(q,0,OBS)],0,'route_observed')
    late=planned(cand('late','route-late','09:10'))
    d=check('late_deadline',late,[row(late,0,OBS)],None,'deadline_estimated_missed');assert d['inspection_index']==0 and d['deadline_status']=='after_schedule_only'
    m=planned(cand('metro-trip','red',mode='metro'))
    check('metro_delay',m,[row(m,0,ADV,effects={'SIGNIFICANT_DELAYS':1})],0,'metro_advisory_observed')
    d=check('metro_no_service',m,[row(m,0,ADV,effects={'NO_SERVICE':1})],None,'metro_no_service_advisory_no_feasible_alternative');assert not d['candidate_assessments'][0]['disrupted'] and d['candidate_assessments'][0]['advisory_no_service']
    m2=planned(cand('metro-trip','red',mode='metro'),b)
    check('metro_no_service_alt',m2,[row(m2,0,ADV,effects={'NO_SERVICE':1}),row(m2,1,OBS)],1,'alternative_due_to_advisory')
    check('partial_no_option',planned(partial=True),[],None,'partial_search_no_option')
    partial=planned(a,partial=True);d=check('partial_with_option',partial,[row(partial,0,OBS)],0,'route_observed');assert d['search_truncated']
    scope='e'*64
    def summary(rows,now=NOW):return build_memory_summary(p,decide(p,rows),now,scope_key=scope)
    s0=summary([row(p,0,OBS,count=1),row(p,1,OBS)])
    s_count=summary([row(p,0,OBS,count=2),row(p,1,OBS)],NOW+1)
    s_state=summary([row(p,0,OBS),row(p,1,UNKNOWN,count=0)],NOW+1)
    s_route=summary([row(p,0,CANCEL),row(p,1,OBS)],NOW+2)
    refresh=deepcopy(s0);refresh['checked_at']=NOW+3;refresh['source_timestamps']['vehicle_positions']=NOW
    rescope=deepcopy(s0);rescope['scope_key']='f'*64
    refeed=deepcopy(s0);refeed['feed_sha256']['bus']='f'*64
    for name,cur,comparable,changed,rec,ev in [('count_only',s_count,True,True,False,True),('nonselected_status',s_state,True,True,False,True),('route_switch',s_route,True,True,True,True),('timestamp_only',refresh,True,False,False,False),('scope_changed',rescope,False,False,False,False),('feed_changed',refeed,False,False,False,False)]:
        d=compare_memory(s0,cur);assert (d['comparable'],d['changed'],d['recommendation_changed'],d['evidence_changed'])==(comparable,changed,rec,ev),(name,d);memory.append({'case':name,'comparable':comparable,'changed':changed,'changes':d['changes']})
    eligible=[r for r in results if r['eligible']]
    print(json.dumps({'label':'SYNTHETIC decision-rule evaluation; not observed transit accuracy','decision_cases':results,'raw_matcher_cases':matcher,'memory_cases':memory,'metrics':{'confirmed_disruption_with_schedule_feasible_alternative':{'eligible_cases':len(eligible),'baseline_selected_disrupted':sum(r['baseline_recommendation']==0 for r in eligible),'policy_selected_disrupted':sum(r['policy_recommendation']==0 for r in eligible)},'false_disruption_controls_passed':sum(r['false_disruption_control'] for r in results),'decision_case_assertions_passed':len(results),'raw_identity_cases_passed':len(matcher),'memory_cases_passed':len(memory)},'limitations':'Both use identical synthetic candidates; alternatives are schedule-feasible, not verified service. No statistical or live-performance inference.'},indent=2))
if __name__=='__main__':main()
