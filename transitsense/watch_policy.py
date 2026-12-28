"""Pure foreground watch change classification; never a live service guarantee."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import re
from .point_commutes import sanitize_point_summary
from .point_decisions import compare_memory, static_candidate_key
MAX_EVENTS=12
_HEX=re.compile(r'[0-9a-fA-F]{64}\Z')
_UNAVAILABLE={'not_checked','invalid_or_mismatched','stale_or_future','unknown','unknown_source','malformed_source','source_version_mismatch','invalid_index_or_itinerary','unknown_upstream_freshness','unknown_advisory_scope'}
_ADVERSE={'provider_cancellation_reported','provider_stop_skipped_reported','metro_no_service_advisory'}
def _digest(value):return value.lower() if isinstance(value,str) and _HEX.fullmatch(value) else None
def _hash(value):return sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()
def _stamp(value):
    if type(value) is not int or not 0<value<2**63:raise ValueError('Invalid watch check timestamp.')
    return value
def _moment(value):
    try:
        dt=datetime.fromisoformat(value) if isinstance(value,str) else value
        if isinstance(dt,datetime) and dt.utcoffset() is not None:return dt.astimezone(timezone.utc).isoformat()
    except (ValueError,OverflowError,OSError):pass
    return None
def _candidate_key(journey):
    return static_candidate_key(journey)
def watch_signatures(planned,decision):
    """Opaque transient hashes, never raw trip/stop IDs or GPS."""
    out={'candidate_scope':None,'recommendation_scope':None,'disruption_scope':None}
    journeys=planned.get('journeys') if isinstance(planned,dict) else None
    if not isinstance(journeys,list) or len(journeys)>6 or not isinstance(decision,dict):return out
    keys=[_candidate_key(j) for j in journeys]
    if any(k is None for k in keys):return out
    out['candidate_scope']=_hash(sorted(keys))
    idx=decision.get('recommended_index')
    if type(idx) is int and 0<=idx<len(keys):out['recommendation_scope']=keys[idx]
    elif idx is not None:return {'candidate_scope':None,'recommendation_scope':None,'disruption_scope':None}
    rows=decision.get('candidate_assessments')
    if not isinstance(rows,list) or len(rows)!=len(keys):return out
    blocked,seen=[],set()
    for row in rows:
        i=row.get('index') if isinstance(row,dict) else None
        if type(i) is not int or not 0<=i<len(keys) or i in seen:return out
        seen.add(i)
        legs=row.get('leg_evidence')
        if not isinstance(legs,list) or len(legs)!=len(journeys[i]['legs']):return out
        for n,leg in enumerate(legs):
            if not isinstance(leg,dict) or leg.get('leg_index')!=n:return out
            status=leg.get('status')
            if leg.get('disrupted') is True and status in _ADVERSE-{'metro_no_service_advisory'}:blocked.append([keys[i],n,status])
            if leg.get('advisory_no_service') is True and status=='relevant_advisory_observed':blocked.append([keys[i],n,'metro_no_service_advisory'])
    out['disruption_scope']=_hash(sorted(blocked))
    return out
def candidate_scope(planned):return watch_signatures(planned,{'recommended_index':None}).get('candidate_scope')
def _summary(value,stamp):
    if isinstance(value,dict) and isinstance(value.get('summary'),dict):value=value['summary']
    return sanitize_point_summary(value,_stamp(stamp))
def _count(row,key):
    value=row.get('counts',{}).get(key)
    return value if type(value) is int and value>=0 else None
def _adverse(row):
    return (_count(row,'confirmed_disruption_legs') or 0,_count(row,'advisory_no_service_candidates') or 0,frozenset(row.get('evidence_statuses',[]))&_ADVERSE)
def _present(a):return bool(a[0] or a[1] or a[2])
def _messages(kind,adverse=None):
    values={
    'baseline':('Watch started','This is the initial check, not a change from historical service.'),
    'scope_changed':('Comparison scope changed','Profile, dated journey or source versions cannot be matched. This is a new baseline, not a live service change.'),
    'search_coverage_changed':('Search coverage changed','The bounded planner returned a different or unverified candidate set. The current decision may differ, but this is not evidence of a service change.'),
    'source_timestamp_regressed':('Source snapshot moved backwards','At least one source reports an older timestamp than the previous check. This does not establish a newer service change.'),
    'disruption_changed':('Reported disruption changed','Fresh matched disruption evidence differs across the same supported options. Review the current decision and operator information; service is not guaranteed.'),
    'disruption_no_longer_confirmed':('Earlier disruption no longer confirmed','The current check does not repeat the earlier matched report. That is not confirmation of restoration or normal service.'),
    'evidence_lost':('Current evidence is less certain','A source became stale, unavailable or mismatched. Earlier observations are historical only; loss of evidence does not mean cancellation or restored service.'),
    'evidence_recovered':('Source evidence available again','A previously unavailable or stale source can now be checked. This does not establish service restoration, punctuality or an arrival guarantee.'),
    'recommendation_changed':('Recommended journey changed','The same supported candidate set has a different conditional recommendation. Review the decision and its evidence; the alternative is not a guaranteed trip.'),
    'deadline_changed':('Deadline assessment changed','The schedule-based deadline assessment changed. This is not a live arrival prediction.'),
    'evidence_changed':('Derived evidence changed','Matching or usable evidence changed within the same candidate set. It does not establish a service failure or guaranteed arrival.')}
    if kind=='disruption_reported':
        has_bus=bool(adverse and (adverse[0] or adverse[2]&(_ADVERSE-{'metro_no_service_advisory'})))
        has_metro=bool(adverse and (adverse[1] or 'metro_no_service_advisory' in adverse[2]))
        if has_bus and has_metro:return ('Matched disruption reports','Fresh evidence identifies a dated bus cancellation/skipped stop and a matching metro no-service advisory. Neither guarantees what will happen to the alternative.')
        if has_metro:return ('Matching metro no-service advisory','A fresh mirrored operator advisory overlaps a supported metro leg; this is not an exact-train cancellation or live arrival prediction.')
        return ('Matched bus disruption reported','Fresh exact dated bus-trip evidence reports cancellation or a skipped boarding/alighting stop. Any alternative remains conditional.')
    return values[kind]
def _event(kind,old,new,now,*,comparable=False,rec_changed=False,scopes=None):
    title,detail=_messages(kind,_adverse(new))
    meaningful=kind not in {'baseline','scope_changed','search_coverage_changed','source_timestamp_regressed'}
    warn=kind in {'scope_changed','search_coverage_changed','source_timestamp_regressed','disruption_reported','disruption_changed','disruption_no_longer_confirmed','evidence_lost','deadline_changed'}
    if kind=='baseline':warn=_present(_adverse(new)) or new.get('deadline_status')=='after_schedule_only'
    fingerprint=_hash([kind,[old.get(k) for k in ('decision_state','recommendation','route_ids','deadline_status','evidence_statuses')],[new.get(k) for k in ('decision_state','recommendation','route_ids','deadline_status','evidence_statuses')],scopes or [],[_count(r,k) for r in (old,new) for k in ('confirmed_disruption_legs','advisory_no_service_candidates','unknown_legs')]])
    return {'kind':kind,'severity':'warn' if warn else 'info','title':title,'detail':detail,'meaningful':meaningful,'comparable':comparable,'recommendation_changed':rec_changed,'fingerprint':fingerprint,'checked_at':now,'previous_decision':old.get('decision_state'),'current_decision':new.get('decision_state'),'previous_recommendation':old.get('recommendation'),'current_recommendation':new.get('recommendation'),'previous_deadline_status':old.get('deadline_status'),'current_deadline_status':new.get('deadline_status'),'deadline_changed':bool(comparable and old.get('deadline_status')!=new.get('deadline_status')),'previous_source_timestamps':dict(old.get('source_timestamps',{})),'source_timestamps':dict(new.get('source_timestamps',{}))}
def _classify(old,new,now,*,old_partial,partial,old_scope,scope,old_rec,rec,old_disruption,disruption):
    scopes=[old_scope,scope,old_rec,rec,old_disruption,disruption,old_partial,partial]
    def event(kind,comparable=False,rec_changed=False):return _event(kind,old,new,now,comparable=comparable,rec_changed=rec_changed,scopes=scopes)
    if not old:return event('baseline')
    comp=compare_memory(old,new)
    if not comp['comparable']:
        if 'search_coverage' in comp.get('changes',[]):return event('search_coverage_changed')
        if 'source_timestamp_regressed' in comp.get('changes',[]):return event('source_timestamp_regressed')
        if all(old.get(k)==new.get(k) for k in ('scope_key','feed_sha256','walk_graph_sha256','network','bus_transfers')):return None
        return event('scope_changed')
    if old_partial!=partial or _count(old,'candidate_count')!=_count(new,'candidate_count') or old_scope!=scope:return event('search_coverage_changed')
    if scope is None or old_scope is None:return None
    old_stamps=old.get('source_timestamps',{});new_stamps=new.get('source_timestamps',{})
    if any(k in old_stamps and v<old_stamps[k] for k,v in new_stamps.items()):return event('source_timestamp_regressed')
    rec_changed=bool(comp['recommendation_changed'] or old_rec!=rec)
    a,b=_adverse(old),_adverse(new);old_bad,new_bad=_present(a),_present(b)
    old_unavailable=set(old.get('evidence_statuses',[]))&_UNAVAILABLE;new_unavailable=set(new.get('evidence_statuses',[]))&_UNAVAILABLE
    if new_bad and not old_bad:return event('disruption_reported',True,rec_changed)
    if new_bad and old_bad and (a!=b or (old_disruption and disruption and old_disruption!=disruption)):return event('disruption_changed',True,rec_changed)
    if old_bad and not new_bad:return event('evidence_lost' if new_unavailable else 'disruption_no_longer_confirmed',True,rec_changed)
    if new_unavailable-old_unavailable:return event('evidence_lost',True,rec_changed)
    if old_unavailable-new_unavailable and not new_unavailable:return event('evidence_recovered',True,rec_changed)
    if comp['deadline_changed']:return event('deadline_changed',True,rec_changed)
    if rec_changed:return event('recommendation_changed',True,True)
    if old.get('decision_state')!=new.get('decision_state') or old.get('evidence_statuses')!=new.get('evidence_statuses') or any(_count(old,k)!=_count(new,k) for k in ('checked_legs','unknown_legs','matching_advisories')):return event('evidence_changed',True)
    return None
def advance_watch(state,summary,*,search_truncated=False,candidate_scope=None,recommendation_scope=None,disruption_scope=None,checked_at=None):
    """Update derived bounded transient timeline on strictly newer checks."""
    if checked_at is None and isinstance(summary,dict):checked_at=summary.get('checked_at')
    now=_stamp(checked_at)
    if type(search_truncated) is not bool:raise ValueError('Invalid watch coverage flag.')
    state=state if isinstance(state,dict) else {}
    previous_at=state.get('last_checked_at')
    if previous_at is not None and now<=_stamp(previous_at):return {'state':deepcopy(state),'event':None}
    new=_summary(summary,now);old=_summary(state['last_summary'],previous_at) if previous_at is not None else {}
    scope,rec,disruption=map(_digest,(candidate_scope,recommendation_scope,disruption_scope))
    old_scope,old_rec,old_disruption=map(_digest,(state.get('last_candidate_scope'),state.get('last_recommendation_scope'),state.get('last_disruption_scope')))
    event=_classify(old,new,now,old_partial=state.get('last_search_truncated',False),partial=search_truncated,old_scope=old_scope,scope=scope,old_rec=old_rec,rec=rec,old_disruption=old_disruption,disruption=disruption)
    events=deepcopy(state.get('events',[])[-MAX_EVENTS:])
    if event is not None:
        if events and events[-1].get('fingerprint')==event['fingerprint']:event=None
        else:events.append(deepcopy(event))
    next_state={'last_summary':new,'last_checked_at':now,'last_search_truncated':search_truncated,'last_candidate_scope':scope,'last_recommendation_scope':rec,'last_disruption_scope':disruption,'events':events[-MAX_EVENTS:]}
    return {'state':next_state,'event':event}
