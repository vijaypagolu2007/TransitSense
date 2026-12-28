"""Pure, conservative live evidence decision for trusted local automatic bus plans."""
from __future__ import annotations
from datetime import timezone
import hashlib
import json
import math
from . import point_decisions as p, walking
from .bus_walk_transfer_policy import transfer_timing
from .map_geometry import inside_bbox

LIVE_STATES={'not_checked','unknown','route_observed','provider_trip','confirmed_disrupted'}
STATES={'invalid_static_scope','no_supported_journey','partial_search_no_option','schedule_only',
        'deadline_estimated_missed','live_evidence_unknown','route_observed','provider_trip_evidence',
        'alternative_recommended','confirmed_disruption_no_feasible_alternative'}
_KNOWN={'route_observed'}|p.TRIP_STATES|p.DISRUPTIONS
_T_KEYS=('mapped_walk_seconds','assumed_gap_seconds','buffer_seconds','explicit_min_seconds',
         'min_total_seconds','actual_wait_seconds','actual_connection_seconds','basis')


def _hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,
                                     allow_nan=False).encode('ascii')).hexdigest()


def _iso(value):
    return value.astimezone(p._IST).isoformat()


def _metadata(value):
    if not isinstance(value,dict) or value.get('mode')!='bus':return None
    digest=p._digest(value.get('sha256'));version=p._version(value.get('feed_version'))
    return {'mode':'bus','sha256':digest,'feed_version':version} if digest and version else None


def _exact_leg(leg):
    if not isinstance(leg,dict) or leg.get('mode')!='bus' or leg.get('timing_basis') not in ('schedule','schedule_approximate'):
        return None
    if (p.static_leg_key(leg) is None or p._route_id(leg.get('route_id')) is None
            or leg.get('from_stop_id')==leg.get('to_stop_id')
            or 'direction_id' not in leg
            or (leg.get('direction_id') is not None and (type(leg['direction_id']) is not int or leg['direction_id'] not in (0,1)))
            or leg.get('departure_window') is not None or leg.get('arrival_window') is not None):return None
    bounds=p._dated_bus_bounds(leg)
    return (bounds[0][0],bounds[1][1]) if bounds else None


def _candidate(planned,j,meta,graph,start,deadline):
    if (not isinstance(j,dict) or j.get('mode')!='bus' or _metadata(j.get('evidence'))!=meta
            or p._moment(j.get('depart_at'))!=start or j.get('live_status')!='not_evaluated'):
        return None
    legs=j.get('legs');walks=j.get('walks')
    if not isinstance(legs,list) or len(legs) not in (1,2) or not isinstance(walks,list):return None
    if type(j.get('transfers')) is not int or j['transfers']!=len(legs)-1:return None
    times=[_exact_leg(l) for l in legs]
    if any(t is None for t in times) or times[0][0]<start:return None
    arrival=times[-1][1]
    if p._arrival(j)!=arrival or p._moment(j.get('arrival'))!=arrival:return None
    if j.get('timing_basis')!=('schedule_approximate' if any(l['timing_basis']=='schedule_approximate' for l in legs) else 'schedule'):return None
    status=p._deadline(arrival,deadline is not None,deadline)
    if j.get('scheduled_deadline_status')!=status:return None
    keys=[p.static_leg_key(l) for l in legs]
    proof=None
    if len(legs)==1:
        if walks or j.get('transfer') is not None or j.get('route_validity')!='static_network_supported':return None
    else:
        if graph is None or len(walks)!=1 or j.get('route_validity')!='static_network_with_verified_walking_transfer':return None
        first,second=legs;w=walks[0];t=j.get('transfer')
        if (first['trip_id']==second['trip_id']
                or len({first['from_stop_id'],first['to_stop_id'],second['from_stop_id'],second['to_stop_id']})!=4
                or not isinstance(t,dict) or t.get('kind')!='walking_stop_change'
                or t.get('from_stop_id')!=first['to_stop_id'] or t.get('to_stop_id')!=second['from_stop_id']
                or not isinstance(w,dict) or w.get('kind')!='transfer'):return None
        if set(t)!={'kind','from_stop_id','to_stop_id',*_T_KEYS}:return None
        ev=w.get('evidence')
        if not isinstance(ev,dict) or p._digest(ev.get('sha256'))!=graph:return None
        rule={'explicit_min_seconds':t.get('explicit_min_seconds'),'basis':t.get('basis')}
        expected=transfer_timing(w,rule,times[0][1],times[1][0])
        if not isinstance(expected,dict) or any(type(t.get(k)) is not type(v) or t.get(k)!=v for k,v in expected.items()):return None
        wstart,wend=p._moment(w.get('departure')),p._moment(w.get('arrival'))
        if wstart!=times[0][1] or wend is None or (wend-wstart).total_seconds()!=expected['mapped_walk_seconds']:return None
        coords=w.get('path')
        if (not isinstance(coords,list) or not 2<=len(coords)<=walking.MAX_PATH_POINTS
                or any(not isinstance(x,dict) or set(x)!={'lat','lon'} or not inside_bbox(x['lat'],x['lon']) for x in coords)):return None
        # Candidate proof hash includes entire directed local path, its source
        # and exact connection arithmetic, but exposes none of those coordinates.
        proof={'graph':graph,'path':coords,'timing':expected,
               'walk':{k:w[k] for k in ('mapped_distance_m','mapped_walk_seconds','origin_snap_m','destination_snap_m','departure','arrival')},
               'source':{k:ev.get(k) for k in ('source','snapshot','sha256','attribution','license_url')}}
    fingerprint=_hash({'legs':keys,'scope':meta,'proof':proof,'depart_at':_iso(start),'arrive_by':_iso(deadline) if deadline else None})
    return {'journey':j,'legs':legs,'fingerprint':fingerprint,'arrival':arrival,'deadline_status':status,
            'endpoints':(legs[0]['from_stop_id'],legs[-1]['to_stop_id'])}


def _validated(planned):
    try:
        if not isinstance(planned,dict) or planned.get('status') not in ('ok','no_route','partial_no_option'):return None
        meta=_metadata(planned.get('evidence'))
        if not meta or 'walk_graph_sha256' not in planned:return None
        raw_graph=planned['walk_graph_sha256'];graph=p._digest(raw_graph)
        if raw_graph is not None and graph is None:return None
        cov=planned.get('coverage')
        if not isinstance(cov,dict) or type(cov.get('search_truncated')) is not bool:return None
        partial=cov['search_truncated'];start=p._moment(planned.get('depart_at'));raw_deadline=planned.get('arrive_by')
        deadline=p._moment(raw_deadline)
        if start is None or (raw_deadline is not None and (deadline is None or deadline<=start)):return None
        if planned.get('live_status')!='not_evaluated' or planned.get('timing_scope')!='published_schedule_only':return None
        journeys=planned.get('journeys')
        if not isinstance(journeys,list) or len(journeys)>3 or bool(journeys)!=(planned['status']=='ok'):return None
        if planned['status']=='partial_no_option' and not partial:return None
        if planned['status']=='no_route' and partial:return None
        items=[]
        for j in journeys:
            c=_candidate(planned,j,meta,graph,start,deadline)
            if c is None:return None
            if items and c['endpoints']!=items[0]['endpoints']:return None
            if any(c['fingerprint']==x['fingerprint'] for x in items):return None
            items.append(c)
        return meta,graph,start,deadline,partial,items
    except (ValueError,TypeError,KeyError,OverflowError,OSError,AttributeError):
        return None


def _invalid(live_requested):
    return {'state':'invalid_static_scope','severity':'warn','title':'Schedule proof unavailable',
            'reason':'The local candidate scope could not be verified. No recommendation or live transfer claim is made.',
            'recommended_index':None,'schedule_best_index':None,'inspection_index':None,'candidate_assessments':[],
            'search_truncated':True,'deadline_status':'unknown','live_requested':live_requested is True}


def assess(planned,wrappers,checked_at,live_requested,*,include_freshness=False):
    """Use only trusted local planner/evidence results; never accepts client evidence."""
    checked=p._stamp(checked_at);scope=_validated(planned)
    if scope is None or checked is None or type(live_requested) is not bool:return _invalid(live_requested)
    meta,graph,start,deadline,partial,items=scope
    slots={};duplicates=set()
    if live_requested and isinstance(wrappers,list) and len(wrappers)<=12:
        for wrapper in wrappers:
            if not isinstance(wrapper,dict):continue
            i,k=wrapper.get('candidate_index'),wrapper.get('leg_index')
            if type(i) is not int or type(k) is not int or not 0<=i<len(items) or not 0<=k<len(items[i]['legs']):continue
            key=(i,k)
            if key in slots or key in duplicates:
                duplicates.add(key);slots.pop(key,None)
            else:slots[key]=wrapper
    elif live_requested and wrappers:
        duplicates={(i,k) for i,c in enumerate(items) for k in range(len(c['legs']))}
    rows=[]
    nested={'evidence':{'bus':meta}}
    for i,c in enumerate(items):
        legs=[]
        for k,leg in enumerate(c['legs']):
            wrapper={} if (i,k) in duplicates else slots.get((i,k))
            live=p._leg_evidence(nested,nested,leg,k,wrapper,checked,live_requested)
            row={key:live[key] for key in ('leg_index','status','disrupted','source_timestamps')}
            # Retain validated per-leg header/check ages and an aggregate oldest
            # matched entity timestamp if the production adapter provides it.
            # The historical memory summary deliberately keeps its old schema.
            if include_freshness and row['status'] in p.BUS_POSITIVE:
                safe=wrapper.get('evidence',{})
                annotation=safe.get('legs',[{}])[0]
                check_stamp=p._stamp(safe.get('checked_at'))
                minimum=annotation.get('minimum_evidence_timestamp')
                if minimum is not None and (type(minimum) is not int or not p._fresh(minimum,checked,p.BUS_MAX_AGE)):
                    row.update(status='stale_or_future',disrupted=False,source_timestamps={})
                else:
                    if check_stamp is not None:row['assessment_checked_at']=check_stamp
                    if minimum is not None:row['minimum_evidence_timestamp']=minimum
            legs.append(row)
        rows.append({'index':i,'fingerprint':c['fingerprint'],'transfers':len(legs)-1,'arrival_latest':_iso(c['arrival']),
                     'deadline_status':c['deadline_status'],'live_state':p._candidate_live(legs),'disrupted':any(r['disrupted'] for r in legs),'leg_evidence':legs})
    ordered=sorted(rows,key=lambda r:(p._moment(r['arrival_latest']),r['transfers'],r['index']))
    best=ordered[0] if ordered else None
    viable=[r for r in ordered if r['deadline_status'] in ('within_schedule_only','not_requested') and not r['disrupted']]
    selected=viable[0] if viable else None
    inspection=selected or next((r for r in ordered if not r['disrupted']),best)
    def idx(row):return row['index'] if row else None
    def result(state,title,reason,severity='info'):
        if partial:reason+=' The bounded search was partial; other options may exist.'
        reason+=' Published schedule only; provider evidence does not verify actual boarding or the walking connection.'
        return {'state':state,'severity':severity,'title':title,'reason':reason,'recommended_index':idx(selected),
                'schedule_best_index':idx(best),'inspection_index':idx(inspection),'candidate_assessments':rows,'search_truncated':partial,
                'deadline_status':(selected or best or {}).get('deadline_status','unknown' if deadline else 'not_requested'),
                'live_requested':live_requested}
    if not ordered:
        return result('partial_search_no_option' if partial else 'no_supported_journey','No supported option found',
                      'No qualifying local scheduled candidate was established. This does not establish absence of service.','warn')
    if selected is None:
        if any(r['deadline_status'] in ('within_schedule_only','not_requested') and r['disrupted'] for r in ordered):
            return result('confirmed_disruption_no_feasible_alternative','Provider reports disruption; no qualifying alternative',
                          'Every sampled schedule-fitting option has a fresh exact cancellation or skipped endpoint report.','warn')
        return result('deadline_estimated_missed','Sampled schedule misses the deadline',
                      'No sampled supported schedule arrival fits the requested deadline. Late options are for inspection only.','warn')
    if best['index']!=selected['index'] and best['disrupted']:
        return result('alternative_recommended','Consider another sampled schedule option',
                      'Fresh exact provider disruption affects the earliest scheduled option. The alternative is schedule-fitting without a confirmed disruption; availability remains unverified.','warn')
    if not live_requested:
        return result('schedule_only','Sampled schedule option','This is the earliest qualifying sampled schedule estimate; live evidence was not requested.')
    if selected['live_state']=='provider_trip':
        return result('provider_trip_evidence','Provider trip evidence observed',
                      'At least one exact dated bus leg has fresh provider trip evidence. Other legs and actual service may remain unknown.')
    if selected['live_state']=='route_observed':
        return result('route_observed','Route observation only',
                      'Fresh route-level observations do not establish the selected trip or its boarding availability.')
    return result('live_evidence_unknown','Live availability unverified',
                  'The sampled schedule option remains an estimate; no sufficient fresh exact provider evidence establishes actual service.')


def summary(planned,decision,checked_at):
    """Allowlisted, derived record for explicit saved-profile memory only."""
    try:
        return _summary(planned,decision,checked_at)
    except (ValueError,TypeError,KeyError,OverflowError,OSError,AttributeError):
        return None


def _summary(planned,decision,checked_at):
    scope=_validated(planned);stamp=p._stamp(checked_at)
    if scope is None or stamp is None or not isinstance(decision,dict) or decision.get('state') not in STATES-{'invalid_static_scope'}:return None
    meta,graph,start,deadline,partial,items=scope
    rows=decision.get('candidate_assessments')
    if (not isinstance(rows,list) or len(rows)!=len(items) or decision.get('search_truncated') is not partial
            or type(decision.get('live_requested')) is not bool):return None
    counts={'candidate_count':len(items),'disrupted_candidates':0,'deadline_fitting_candidates':0,'checked_legs':0,'unknown_legs':0}
    keys=[];disrupted=[];timestamps={}
    for i,(row,c) in enumerate(zip(rows,items)):
        if (not isinstance(row,dict) or type(row.get('index')) is not int or row['index']!=i or row.get('fingerprint')!=c['fingerprint']
                or row.get('deadline_status')!=c['deadline_status'] or p._moment(row.get('arrival_latest'))!=c['arrival']
                or type(row.get('disrupted')) is not bool or row.get('live_state') not in LIVE_STATES
                or type(row.get('transfers')) is not int or row['transfers']!=len(c['legs'])-1):return None
        keys.append(c['fingerprint'])
        counts['deadline_fitting_candidates']+=row['deadline_status']=='within_schedule_only'
        legs=row.get('leg_evidence')
        if not isinstance(legs,list) or len(legs)!=len(c['legs']):return None
        for k,e in enumerate(legs):
            if not isinstance(e,dict) or type(e.get('leg_index')) is not int or e['leg_index']!=k:return None
            status=e.get('status')
            if (status not in p.EVIDENCE_STATES-p.METRO_POSITIVE-{'metro_no_service_advisory'}
                    or type(e.get('disrupted')) is not bool or e['disrupted']!=(status in p.DISRUPTIONS)):return None
            source=e.get('source_timestamps')
            if not isinstance(source,dict) or set(source)-{'vehicle_positions','trip_updates'}:return None
            if status in p.BUS_POSITIVE and 'vehicle_positions' not in source:return None
            if status in p.TRIP_STATES|p.DISRUPTIONS and 'trip_updates' not in source:return None
            for name,t in source.items():
                if type(t) is not int or not p._fresh(t,stamp,p.BUS_MAX_AGE):return None
                timestamps[name]=max(t,timestamps.get(name,t))
            counts['checked_legs']+=status!='not_checked'
            counts['unknown_legs']+=status not in _KNOWN
        if row['disrupted']!=any(e['disrupted'] for e in legs) or row['live_state']!=p._candidate_live(legs):return None
        if row['disrupted']:disrupted.append(c['fingerprint'])
    counts['disrupted_candidates']=len(disrupted)
    ordered=sorted(rows,key=lambda r:(p._moment(r['arrival_latest']),r['transfers'],r['index']))
    best=ordered[0] if ordered else None
    viable=[r for r in ordered if not r['disrupted'] and r['deadline_status'] in ('within_schedule_only','not_requested')]
    selected=viable[0] if viable else None
    for k,expected in (('recommended_index',selected),('schedule_best_index',best)):
        value=decision.get(k)
        if expected is None:
            if value is not None:return None
        elif type(value) is not int or value!=expected['index']:return None
    dstatus=(selected or best or {}).get('deadline_status','unknown' if deadline else 'not_requested')
    if decision.get('deadline_status')!=dstatus:return None
    scope_key=_hash([meta,graph,_iso(start),_iso(deadline) if deadline else None,sorted(keys)])
    return {'checked_at':stamp,'depart_at':_iso(start),'arrive_by':_iso(deadline) if deadline else None,
            'feed_sha256':meta['sha256'],'feed_version':meta['feed_version'],'graph_sha256':graph,
            'candidate_scope_key':scope_key,'search_truncated':partial,'state':decision['state'],'deadline_status':dstatus,
            'recommendation_key':selected['fingerprint'] if selected else None,'schedule_best_key':best['fingerprint'] if best else None,
            'disrupted_candidate_keys':sorted(disrupted),'source_timestamps':timestamps,**counts}
