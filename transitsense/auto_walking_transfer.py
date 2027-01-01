"""Bounded schedule-first discovery of one different-stop walking bus change."""
from __future__ import annotations
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
import math
import sqlite3
from time import monotonic
from . import routing, walking, map_geometry, search_limits
from .walking_bus_transfer import _scope, _moment, _LEG_FIELDS
from .walk_to_stops import _digest, verify_directed_path
from .walk_to_stops_policy import validate_path
from .bus_walk_transfer_policy import BUFFER_SECONDS, get_stop, validate_leg, transfer_rule, required_transfer_seconds, transfer_timing

MAX_ROWS=12000
MAX_ENDPOINTS=512
MAX_GRID_CHECKS=12000
MAX_PAIRS=12
MAX_GRAPH_CHECKS=6
MAX_SECONDS=10
MAX_FIRST_PER_STOP=3
MAX_BACK_PER_SUFFIX=3
MAX_WALK_M=600
MAX_SNAP_M=30
CELL=.006
LIMIT=3
NOTE=('Published schedule only. The automatic search samples first departures within two hours and transfer arrivals within four hours. '
      'The independent direct baseline retains its existing longer schedule search horizon. This pilot excludes frequency templates. '
      'Nearby stops are only candidates: every displayed walking change has a verified directed mapped graph path and dated bus legs. '
      'No actual boarding, accessibility, entrance, crossing, snap-gap traversal or live service is verified. '
      'The transfer includes separately assumed gap time, five minutes of buffer or a stricter indexed minimum. '
      'This is a bounded comparison, not an exhaustive or guaranteed best route.')


def _key(l):
    return l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']


def _public_leg(candidate):
    """Only materialize ISO strings for a survivor before rechecking the leg."""
    return {**candidate, "departure": routing._iso(candidate["departure"]),
            "arrival": routing._iso(candidate["arrival"])}


def _leg(endpoint, other, service_date, epoch, forward):
    tid,route,service,headsign,direction,sequence,sid,arr,dep,tp=endpoint
    seq2,sid2,arr2,dep2,tp2=other
    if forward:
        a,b,s,t,board,alight,tpa,tpb=sequence,seq2,sid,sid2,dep,arr2,tp,tp2
    else:
        a,b,s,t,board,alight,tpa,tpb=seq2,sequence,sid2,sid,dep2,arr,tp2,tp
    if type(a) is not int or type(b) is not int or not a<b or type(board) is not int or type(alight) is not int or not 0<=board<=alight:return None
    return {'trip_id':tid,'route_id':route,'headsign':headsign,'direction_id':direction,'from_sequence':a,'to_sequence':b,
            'from_stop_id':s,'to_stop_id':t,'service_date':service_date,'departure':epoch+board,
            'arrival':epoch+alight,'timing_basis':'schedule_approximate' if 0 in (tpa,tpb) else 'schedule','mode':'bus'}


def _expand(conn,sid,start,finish,forward,cov,allow,truncate):
    groups=defaultdict(list);side='front' if forward else 'back';countkey=side+'_rows'
    for delta in (-1,0,1):
        if not allow():break
        day=start.date()+timedelta(days=delta);base=routing._midnight(day)
        lo=max(0,math.ceil(start.timestamp())-base)
        hi=math.floor((start+timedelta(hours=2) if forward else finish).timestamp())-base
        if hi<lo:continue
        field='departure' if forward else 'arrival';gate='pickup_type' if forward else 'drop_off_type'
        endpoints=conn.execute(f'''SELECT t.trip_id,t.route_id,t.service_id,t.headsign,t.direction_id,s.sequence,s.stop_id,s.arrival,s.departure,s.timepoint
            FROM stop_times s JOIN trips t ON t.trip_id=s.trip_id JOIN routes r ON r.route_id=t.route_id
            WHERE s.stop_id=? AND s.{field} BETWEEN ? AND ? AND (s.{gate}=0 OR s.{gate} IS NULL)
            AND NOT EXISTS(SELECT 1 FROM frequencies f WHERE f.trip_id=t.trip_id)
            ORDER BY s.{field},s.trip_id,s.sequence LIMIT ?''',(sid,lo,hi,MAX_ENDPOINTS+1)).fetchall()
        if len(endpoints)>MAX_ENDPOINTS:truncate(side+'_endpoint_cap')
        endpoints=endpoints[:MAX_ENDPOINTS]
        active=routing._active_days(conn,(e[2] for e in endpoints),[day])
        stamp = day.isoformat()
        for e in endpoints:
            if not allow():break
            if day not in active[e[2]]:continue
            remain=MAX_ROWS-cov[countkey]
            if remain<=0:truncate(side+'_row_cap');break
            if forward:
                op,field,gate,low,high='>','arrival','drop_off_type',e[8],math.floor(finish.timestamp())-base
            else:
                op,field,gate,low,high='<','departure','pickup_type',max(0,math.ceil(start.timestamp())-base),e[7]
            others=conn.execute(f'''SELECT s.sequence,s.stop_id,s.arrival,s.departure,s.timepoint FROM stop_times s
                JOIN stops p ON p.stop_id=s.stop_id WHERE s.trip_id=? AND s.sequence {op} ?
                AND s.{field} BETWEEN ? AND ? AND (s.{gate}=0 OR s.{gate} IS NULL)
                AND (p.location_type=0 OR p.location_type IS NULL) ORDER BY s.sequence LIMIT ?''',
                (e[0],e[5],low,high,remain+1)).fetchall()
            if len(others)>remain:truncate(side+'_row_cap')
            for other in others[:remain]:
                cov[countkey]+=1
                leg=_leg(e,other,stamp,base,forward)
                if leg is not None:groups[other[1]].append(leg)
        if cov[countkey]>=MAX_ROWS:truncate(side+'_row_cap');break
    cov[side+'_stops']=len(groups)
    return groups


def _suffix(legs):
    # Compare service-day instants numerically, including trips after 24:00.
    ordered = sorted(((leg["departure"], leg["arrival"], _key(leg), leg) for leg in legs),
                     key=lambda r: r[:3])
    departures = [row[0] for row in ordered]
    suffix = [()] * (len(ordered) + 1)
    best = []
    for i in range(len(ordered)-1, -1, -1):
        row = ordered[i]
        ranked = sorted((row, *best), key=lambda x: (x[1], x[0], x[2]))
        distinct = {}
        for item in ranked:
            distinct.setdefault(item[3]["trip_id"], item)
        best = list(distinct.values())[:MAX_BACK_PER_SUFFIX]
        suffix[i] = tuple(x[3] for x in best)
    return departures, suffix


def _second(index,ready,trip):
    times,suffix=index
    return [l for l in suffix[bisect_left(times,ready)] if l['trip_id']!=trip]


def _first(legs,truncate):
    ranked=sorted(legs,key=lambda l:(l["arrival"],l["departure"],_key(l)))
    chosen=[];seen=set()
    for l in ranked:
        if l['trip_id'] in seen:continue
        chosen.append(l);seen.add(l['trip_id'])
        if len(chosen)>MAX_FIRST_PER_STOP:truncate('front_per_stop_cap');break
    return chosen[:MAX_FIRST_PER_STOP]


def _walk_proof(graph,a,b,digest):
    raw=graph.route(a,b,max_distance_m=MAX_WALK_M,max_snap_m=MAX_SNAP_M)
    walk=validate_path(raw,a,b,digest,maximum=MAX_WALK_M)
    if walk is None:return (None if getattr(graph, "last_limit", None) else False),None
    coords=[(p['lat'],p['lon']) for p in walk['path']]
    exact=math.fsum(walking.distance_m(p,q) for p,q in zip(coords,coords[1:]))+walking.distance_m((a['lat'],a['lon']),coords[0])+walking.distance_m(coords[-1],(b['lat'],b['lon']))
    if exact>MAX_WALK_M:return False,None
    walk["graph_elapsed_seconds"] = max(raw["estimated_seconds"], math.ceil(exact / walking.WALK_MPS))
    verified=verify_directed_path(graph,walk,a,b,digest)
    return verified,walk if verified is True else None


def plan(conn,graph,origin_id,destination_id,depart,deadline=None,*,snap_screening=False):
    start,by=_moment(depart),_moment(deadline);meta={}
    cov={'search_truncated':False,'front_rows':0,'back_rows':0,'front_stops':0,'back_stops':0,'grid_checks':0,'near_pairs':0,'time_compatible_pairs':0,'graph_checks':0,'planning_calls':0,'truncation_reasons':[]}
    def truncate(reason):
        cov['search_truncated']=True
        if reason not in cov['truncation_reasons']:cov['truncation_reasons'].append(reason)
    def answer(status,rows=(),reason=None):
        rows=list(rows);chosen=next((i for i,j in enumerate(rows) if j['scheduled_deadline_status']!='after_schedule_only'),None)
        return {'status':status,'journeys':rows,'selected':0 if rows else None,'recommended_index':chosen,'coverage':cov,'depart_at':start.isoformat() if start else None,'arrive_by':by.isoformat() if by else None,'evidence':meta,'timing_scope':'published_schedule_only','live_status':'not_evaluated','note':NOTE,**({'reason':reason} if reason else {})}
    if (start is None or origin_id==destination_id or not all(isinstance(x,str) and 1<=len(x)<=256 for x in (origin_id,destination_id)) or (deadline is not None and (by is None or by<=start or by-start>timedelta(hours=24)))):
        return answer('invalid_request',reason='Choose two distinct exact bus stops and a dated departure.')
    if conn is None:return answer('unavailable',reason='Local bus schedule unavailable.')
    begun=monotonic()
    def allow():
        reason = search_limits.stopped()
        if reason:
            truncate(reason)
            return False
        if monotonic()-begun>=MAX_SECONDS:truncate('soft_time_budget');return False
        return True
    def journey(legs,walks,transfer=None):
        arrival=legs[-1]['arrival'];last=datetime.fromisoformat(arrival)
        out={'mode':'bus','legs':legs,'walks':walks,'depart_at':start.isoformat(),'arrival':arrival,'arrival_window':[arrival,arrival],'transfers':len(legs)-1,'evidence':meta,'route_validity':'static_network_with_verified_walking_transfer' if transfer else 'static_network_supported','timing_basis':'schedule_approximate' if any(l['timing_basis']=='schedule_approximate' for l in legs) else 'schedule','scheduled_deadline_status':'not_requested' if by is None else ('within_schedule_only' if last<=by else 'after_schedule_only'),'live_status':'not_evaluated'}
        if transfer:out['transfer']=transfer
        return out
    def rank(j):return datetime.fromisoformat(j['arrival']),j['transfers'],tuple(_key(l) for l in j['legs'])
    direct=[];mixed=[];seen=set()
    try:
        scope,meta0=_scope(conn)
        if scope is None:return answer('unavailable',reason='Local bus schedule provenance unavailable.')
        meta=meta0
        if get_stop(conn,origin_id) is None or get_stop(conn,destination_id) is None:return answer('invalid_request',reason='Choose existing exact bus stops, not parent stations.')
        digest=_digest(graph)
        def same_scope():return _scope(conn)[0]==scope and (digest is None or _digest(graph)==digest)
        cov['planning_calls']=1
        base=routing.plan_journeys(conn,origin_id,destination_id,start,max_transfers=0,limit=LIMIT)
        if base.get('status') not in ('ok','no_route'):truncate('baseline_unavailable')
        options=base.get('journeys',[])
        if len(options)>=LIMIT:truncate('direct_candidate_cap')
        for j in options[:LIMIT]:
            legs=j.get('legs',[])
            if len(legs)!=1:continue
            leg=legs[0]
            if validate_leg(conn,leg,origin_id,destination_id,start):
                direct.append(journey([{**{k:leg[k] for k in _LEG_FIELDS if k in leg},'mode':'bus'}],[]))
        direct.sort(key=rank)
        if not same_scope():return answer('unavailable',reason='Local source changed; all results discarded.')
        if digest is None:
            truncate('walking_source_unavailable')
            return answer('ok',direct[:LIMIT]) if direct else answer('unavailable',reason='Walking graph unavailable and no direct schedule option established.')
        finish=start+timedelta(hours=4)
        # Only our local endpoint/sequence prefilter is interruptible; do not
        # set a progress handler around the existing direct baseline.
        conn.set_progress_handler(lambda:0 if allow() else 1,10000)
        try:
            front=_expand(conn,origin_id,start,finish,True,cov,allow,truncate)
            back=_expand(conn,destination_id,start,finish,False,cov,allow,truncate)
        except sqlite3.OperationalError:
            if allow():raise
            front,back={},{}
        finally:
            search_limits.restore_progress_handler(conn)
        if not same_scope():return answer('unavailable',reason='Local source changed; all results discarded.')
        locations={};grid=defaultdict(list);back_index={};firsts={}
        for sid in sorted(back):
            if not allow():break
            if sid in (origin_id,destination_id):continue
            stop=get_stop(conn,sid)
            if stop is None:continue
            locations[sid]=stop;grid[(math.floor(stop['lat']/CELL),math.floor(stop['lon']/CELL))].append(sid)
            back_index[sid]=_suffix(back[sid])
            if len(back[sid])>MAX_BACK_PER_SUFFIX:truncate('back_suffix_cap')
        pairs=[];halt=False
        for sid in sorted(front):
            if not allow():break
            if sid in (origin_id,destination_id):continue
            a=get_stop(conn,sid)
            if a is None:continue
            first=_first(front[sid],truncate);firsts[sid]=first;locations[sid]=a
            x,y=math.floor(a['lat']/CELL),math.floor(a['lon']/CELL)
            for i in range(x-1,x+2):
                for k in range(y-1,y+2):
                    for end in grid[(i,k)]:
                        if cov['grid_checks']>=MAX_GRID_CHECKS or not allow():
                            if cov['grid_checks']>=MAX_GRID_CHECKS:truncate('grid_cap')
                            halt=True;break
                        if sid==end:continue
                        cov['grid_checks']+=1;b=locations[end]
                        gap=map_geometry.distance_m(a['lat'],a['lon'],b['lat'],b['lon'])
                        if gap>MAX_WALK_M:continue
                        cov['near_pairs']+=1
                        # Even an unobstructed walk needs time in addition
                        # to the wait floor. This lower bound only prunes
                        # impossible pairs. Every survivor still needs proof.
                        minimum = BUFFER_SECONDS + math.floor(max(0., gap - .51) / walking.WALK_MPS)
                        if not any(_second(back_index[end], f["arrival"] + minimum, f["trip_id"])
                                   for f in first):
                            continue
                        rule=transfer_rule(conn,a,b)
                        if rule is None:continue
                        required = max(minimum, rule['explicit_min_seconds'])
                        possible = [leg for f in first
                                    for leg in _second(back_index[end], f["arrival"] + required, f['trip_id'])]
                        if not possible:continue
                        cov['time_compatible_pairs']+=1
                        earliest=min(l["arrival"] for l in possible)
                        pairs.append((earliest,gap,sid,end,rule));pairs.sort(key=lambda p:p[:4])
                        if len(pairs)>MAX_PAIRS:pairs.pop();truncate('pair_shortlist_cap')
                    if halt:break
                if halt:break
            if halt:break
        for _,_,a_id,b_id,rule in pairs:
            if not allow():break
            if cov['graph_checks']>=MAX_GRAPH_CHECKS:truncate('graph_check_cap');break
            if not same_scope():return answer('unavailable',reason='Local source changed; all results discarded.')
            # Opt-in parent point planner can preflight the strict nearest
            # node gate. This cannot establish a directed walking path.
            if snap_screening is True and not graph.screen_pair(locations[a_id],locations[b_id]):
                continue
            cov['graph_checks']+=1
            proof,walk=_walk_proof(graph,locations[a_id],locations[b_id],digest)
            if not allow():break
            if proof is None:truncate('graph_proof_cap');continue
            if proof is not True:continue
            required=required_transfer_seconds(walk,rule)
            if type(required) is not int or required<=0:continue
            for candidate in firsts[a_id]:
                if not allow():break
                first = _public_leg(candidate)
                first_proof=validate_leg(conn,first,origin_id,a_id,start)
                if first_proof is None:continue
                arrival=first_proof[1];ready=arrival+timedelta(seconds=required)
                for candidate2 in _second(back_index[b_id],ready.timestamp(),first['trip_id']):
                    if not allow():break
                    second = _public_leg(candidate2)
                    second_proof=validate_leg(conn,second,b_id,destination_id,ready)
                    if second_proof is None:continue
                    timing=transfer_timing(walk,rule,arrival,second_proof[0]);key=(_key(first),_key(second))
                    if timing is None or key in seen:continue
                    seen.add(key)
                    row={**walk,'kind':'transfer','departure':arrival.isoformat(),'arrival':(arrival+timedelta(seconds=timing['mapped_walk_seconds'])).isoformat()}
                    mixed.append(journey([first,second],[row],{'kind':'walking_stop_change','from_stop_id':a_id,'to_stop_id':b_id,**timing}))
        allow()  # A final expensive proof can cross the soft deadline.
        if not same_scope():return answer('unavailable',reason='Local source changed; all results discarded.')
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,OverflowError,AttributeError,IndexError):
        # A failed automatic branch must not erase an already established
        # direct schedule unless we can no longer confirm its source scope.
        if direct:
            try:
                unchanged=same_scope()
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,OverflowError,AttributeError):
                unchanged=False
            if unchanged:
                truncate('automatic_proof_unavailable')
                return answer('ok',direct[:LIMIT],reason='Automatic walking-change proof unavailable; only previously validated direct schedule options are shown.')
        return answer('unavailable',reason='Local schedule or walking proof could not be completed.')
    all_rows=sorted([*direct,*mixed],key=rank)
    chosen=[]
    for pool in (direct,sorted(mixed,key=rank)):
        if pool:chosen.append(pool[0])
    chosen.extend(j for j in all_rows if j not in chosen)
    if len(chosen)>LIMIT:truncate('output_candidate_cap')
    rows=sorted(chosen[:LIMIT],key=rank)
    if rows:return answer('ok',rows)
    return answer('partial_no_option' if cov['search_truncated'] else 'no_route',reason='No supported option found in the bounded automatic schedule search.')
