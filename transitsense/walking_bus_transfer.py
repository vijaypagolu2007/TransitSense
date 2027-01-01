"""Explicit four-stop bus/walk/bus schedule pilot; no inferred transfer stop."""
from __future__ import annotations
from datetime import datetime,timedelta
import math,re,sqlite3
from time import monotonic
from . import routing,walking
from .multimodal import _feed_metadata
from .walk_to_stops import _digest,verify_directed_path
from .walk_to_stops_policy import validate_path
from .bus_walk_transfer_policy import get_stop,validate_leg,transfer_rule,required_transfer_seconds,transfer_timing
MAX_WALK_M=600
MAX_SNAP_M=30
MAX_PLANS=4
MAX_SECONDS=10
LIMIT=3
NOTE=('Four explicitly selected indexed bus stops and a directed mapped OSM walking transfer only. Published schedules are estimates, not live arrival or guaranteed service. Unverified endpoint snap gaps are accounted for separately as a conservative timing assumption; no gap connection, entrance, crossing, accessibility or current conditions are verified. The connection includes an assumed five-minute buffer or a stricter applicable indexed GTFS minimum. Only bounded direct-leg searches are sampled; other options may exist.')
def _moment(value):
    try:
        if not isinstance(value,datetime) or value.utcoffset() is None:return None
        return value.astimezone(routing.IST)
    except (ValueError,TypeError,OverflowError,OSError):return None
def _scope(conn):
    meta=_feed_metadata(conn)
    if (meta.get('mode')!='bus' or not re.fullmatch(r'[0-9a-f]{64}',meta.get('sha256','')) or not meta.get('feed_version')):return None,None
    return (meta['sha256'],meta['feed_version']),meta
_LEG_FIELDS=('trip_id','route_id','headsign','direction_id','from_stop_id','to_stop_id','from_sequence','to_sequence','service_date','departure','arrival','timing_basis','note')
def plan(conn,graph,origin_id,transfer_from_id,transfer_to_id,destination_id,depart,deadline=None):
    """At most four bounded static direct-leg calls and one graph route/proof."""
    start,by=_moment(depart),_moment(deadline)
    coverage={'search_truncated':False,'planning_calls':0}
    meta={}
    def answer(status,rows=(),reason=None):
        rows=list(rows)
        chosen=next((i for i,j in enumerate(rows) if j['scheduled_deadline_status']!='after_schedule_only'),None)
        return {'status':status,'journeys':rows,'selected':0 if rows else None,'recommended_index':chosen,'coverage':dict(coverage),'depart_at':start.isoformat() if start else None,'arrive_by':by.isoformat() if by else None,'evidence':meta,'timing_scope':'published_schedule_only','live_status':'not_evaluated','note':NOTE,**({'reason':reason} if reason else {})}
    ids=(origin_id,transfer_from_id,transfer_to_id,destination_id)
    if (any(not isinstance(k,str) or not 1<=len(k)<=256 for k in ids) or len(set(ids))!=4 or start is None or (deadline is not None and (by is None or by<=start or by-start>timedelta(hours=24)))):
        return answer('invalid_request',reason='Choose four distinct exact bus stops and a dated departure; an optional deadline must be later and within one day.')
    begun=monotonic()
    digest=_digest(graph)
    if conn is None or digest is None:
        return answer('unavailable',reason='Local bus schedule or mapped walking graph is unavailable.')
    try:
        scope,meta0=_scope(conn)
        if scope is None:return answer('unavailable',reason='Local bus schedule provenance is unavailable.')
        meta=meta0
        stops=[get_stop(conn,i) for i in ids]
        if any(s is None for s in stops):return answer('invalid_request',reason='Choose existing exact indexed bus stops, not a parent station.')
        _,a,b,_=stops
        rule=transfer_rule(conn,a,b)
        if rule is None:return answer('no_route',reason='An applicable indexed transfer rule prohibits or cannot establish this stop change.')
        raw=graph.route(a,b,max_distance_m=MAX_WALK_M,max_snap_m=MAX_SNAP_M)
        walk=validate_path(raw,a,b,digest,maximum=MAX_WALK_M)
        if walk is None and getattr(graph, "last_limit", None):
            coverage['search_truncated']=True
            return answer('partial_no_option',reason='Walking search reached a work or source limit. Retry the transfer.')
        if walk is None:
            if _digest(graph)!=digest:return answer('unavailable',reason='Walking source changed; no result is reused.')
            return answer('unsupported_walk',reason='No supported mapped walking path within the 600 m / 30 m snap limits was found.')
        coords=[(p['lat'],p['lon']) for p in walk['path']]
        exact=math.fsum(walking.distance_m(p,q) for p,q in zip(coords,coords[1:]))
        exact+=walking.distance_m((a['lat'],a['lon']),coords[0])+walking.distance_m(coords[-1],(b['lat'],b['lon']))
        if exact>MAX_WALK_M:return answer('unsupported_walk',reason='Mapped path and endpoint offsets exceed the walking transfer bound.')
        walk["graph_elapsed_seconds"] = max(raw["estimated_seconds"], math.ceil(exact / walking.WALK_MPS))
        verified=verify_directed_path(graph,walk,a,b,digest)
        if _digest(graph)!=digest:return answer('unavailable',reason='Walking source changed; no result is reused.')
        if verified is None:
            coverage['search_truncated']=True
            return answer('partial_no_option',reason='Directed graph proof reached its validation budget.')
        if verified is not True:return answer('unsupported_walk',reason='The directed graph path could not be verified.')
        required=required_transfer_seconds(walk,rule)
        if type(required) is not int or required<=0:return answer('unsupported_walk',reason='The walking and connection timing proof was unavailable.')
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,OverflowError,AttributeError):
        return answer('unavailable',reason='Local schedule or mapped walking proof could not be checked.')
    def same_scope():
        try:return _digest(graph)==digest and _scope(conn)[0]==scope
        except (OSError,sqlite3.Error,ValueError,TypeError,RuntimeError):return False
    def search(x,y,ready):
        if coverage['planning_calls']>=MAX_PLANS or monotonic()-begun>=MAX_SECONDS:
            coverage['search_truncated']=True;return []
        coverage['planning_calls']+=1
        result=routing.plan_journeys(conn,x,y,ready,max_transfers=0,limit=LIMIT)
        if not isinstance(result,dict) or result.get('status') not in ('ok','no_route'):
            coverage['search_truncated']=True;return []
        journeys=result.get('journeys')
        if not isinstance(journeys,list):
            coverage['search_truncated']=True;return []
        if len(journeys)>=LIMIT:coverage['search_truncated']=True
        validated=[]
        for option in journeys[:LIMIT]:
            legs=option.get('legs') if isinstance(option,dict) else None
            if not isinstance(legs,list) or len(legs)!=1:continue
            leg=legs[0]
            proof=validate_leg(conn,leg,x,y,ready)
            if proof is not None:
                cleaned={k:leg[k] for k in _LEG_FIELDS if k in leg};cleaned['mode']='bus'
                validated.append((cleaned,*proof))
        return validated
    rows=[];seen=set()
    try:
        firsts=search(origin_id,transfer_from_id,start)
        for first,first_depart,first_arrival in firsts:
            if not same_scope():return answer('unavailable',reason='Local source changed; no comparison is retained.')
            ready=first_arrival+timedelta(seconds=required)
            for second,second_depart,second_arrival in search(transfer_to_id,destination_id,ready):
                if first['trip_id']==second['trip_id']:continue
                timing=transfer_timing(walk,rule,first_arrival,second_depart)
                if timing is None:continue
                signature=tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in (first,second))
                if signature in seen:continue
                seen.add(signature)
                walk_row={**walk,'kind':'transfer','departure':first_arrival.isoformat(),'arrival':(first_arrival+timedelta(seconds=timing['mapped_walk_seconds'])).isoformat()}
                transfer={'kind':'walking_stop_change','from_stop_id':transfer_from_id,'to_stop_id':transfer_to_id,**timing}
                arrive=second_arrival.isoformat()
                rows.append({'mode':'bus','legs':[first,second],'walks':[walk_row],'transfer':transfer,'depart_at':start.isoformat(),'arrival':arrive,'arrival_window':[arrive,arrive],'transfers':1,'evidence':meta,'route_validity':'static_network_with_verified_walking_transfer','timing_basis':'schedule_approximate' if any(l['timing_basis']=='schedule_approximate' for l in (first,second)) else 'schedule','scheduled_deadline_status':'not_requested' if by is None else ('within_schedule_only' if second_arrival<=by else 'after_schedule_only'),'live_status':'not_evaluated'})
        if not same_scope():return answer('unavailable',reason='Local source changed; no comparison is retained.')
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,OverflowError,AttributeError):
        return answer('unavailable',reason='A local schedule or graph proof could not be completed.')
    rows.sort(key=lambda j:(datetime.fromisoformat(j['arrival']),datetime.fromisoformat(j['legs'][0]['departure']),tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in j['legs'])))
    if len(rows)>LIMIT:coverage['search_truncated']=True
    if rows:return answer('ok',rows[:LIMIT])
    return answer('partial_no_option' if coverage['search_truncated'] else 'no_route',reason='No supported two-leg scheduled option was found in the bounded explicit stop-change search.')
