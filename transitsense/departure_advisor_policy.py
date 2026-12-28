"""Pure schedule-only summary for one explicitly requested departure sample."""
from datetime import timedelta
import unicodedata
import re
from . import point_decisions as pd
from .map_geometry import inside_bbox,distance_m

_REASONS={
 'fits_schedule':'A supported schedule and mapped-walk estimate fits the deadline; actual service is unverified.',
 'estimated_late':'The known latest schedule and mapped-walk estimate misses the deadline; inspection only.',
 'no_supported_option':'No qualifying itinerary was established by this bounded static search; this does not establish absence of service.',
 'partial_no_option':'No qualifying itinerary was found before the bounded search stopped; other routes may exist.',
 'unknown':'This sample could not be verified against the requested scope, local sources and timing.'}

def _slot(status,partial=None,arrival=None,buffer=None,transfers=None,routes=None):
    reason=_REASONS[status]
    if partial is True and status in ('fits_schedule','estimated_late'):
        reason+=' Search was partial; other supported options may exist.'
    return {'status':status,'search_partial':partial,'arrival_latest':arrival.isoformat() if arrival else None,
            'buffer_seconds':buffer,'transfers':transfers,'route_numbers':list(routes or []),'reason':reason}

def _public_number(leg):
    value=leg.get('route_number')
    if not isinstance(value,str) or not value.strip() or len(value)>100 or any(unicodedata.category(c).startswith('C') for c in value):return None
    value=value.strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 /()&+-]{0,39}',value):return None
    for k in ('trip_id','route_id','from_stop_id','to_stop_id'):
        raw=leg.get(k)
        if isinstance(raw,str) and (value==raw or len(raw)>=4 and raw in value):return None
    return value

def _walk(w,kind,stop,graph):
    if not isinstance(w,dict) or w.get('kind')!=kind or w.get('type')!='osm_pedestrian_path':return None
    ends=(w.get('from'),w.get('to'));path=w.get('path');proof=w.get('evidence')
    if (not isinstance(path,list) or not 1<=len(path)<=30000 or any(not isinstance(p,dict) or not inside_bbox(p.get('lat'),p.get('lon')) for p in (*ends,*path))
            or ends[1 if kind=='access' else 0].get('stop_id')!=stop
            or not isinstance(proof,dict) or pd._digest(proof.get('sha256'))!=graph):return None
    fields=('distance_m','estimated_seconds','origin_snap_m','destination_snap_m','elapsed_seconds','station_access_allowance_seconds')
    vals=[w.get(k) for k in fields]
    if any(type(v) is not int or v<0 for v in vals):return None
    distance,seconds,snap1,snap2,elapsed,allowance=vals
    if max(snap1,snap2)>30 or distance+snap1+snap2>1800 or seconds>1502 or elapsed!=seconds or allowance!=0:return None
    if distance+snap1+snap2>0 and seconds<=0:return None
    dist=lambda a,b:distance_m(a['lat'],a['lon'],b['lat'],b['lon'])
    if dist(ends[0],path[0])>snap1+2 or dist(ends[1],path[-1])>snap2+2 or distance+2<dist(path[0],path[-1]) or (distance>0 and len(path)<2):return None
    start,end=pd._moment(w.get('departure')),pd._moment(w.get('arrival'))
    if start is None or end is None or (end-start).total_seconds()!=elapsed:return None
    return start,end,elapsed

def _point(value):
    if not isinstance(value,dict) or not inside_bbox(value.get('lat'),value.get('lon')):return None
    return value['lat'],value['lon']


def _candidate(planned,j,depart,graph,allowed):
    if not isinstance(j,dict) or j.get('mode')!='bus' or pd._moment(j.get('depart_at'))!=depart:return False
    if pd._meta(planned,j,'bus') is None or not isinstance(j.get('evidence'),dict) or set(j['evidence'])!={'bus'}:return False
    legs=pd._legs(j,planned);n=j.get('transfers')
    if not legs or type(n) is not int or n!=len(legs)-1 or n>allowed or pd._arrival(j) is None or pd._arrival(j)<depart:return False
    walks=j.get('walks')
    if not isinstance(walks,list) or len(walks)!=2 or not all(isinstance(w,dict) for w in walks):return False
    if _point(walks[0].get('from'))!=_point(planned.get('origin')) or _point(walks[1].get('to'))!=_point(planned.get('destination')):return False
    if n==1:return True  # _legs verifies exact same-stop connection, buffer, chronology and graph evidence.
    if j.get('route_validity')!='static_network_and_mapped_walk_supported' or j.get('transfer') is not None:return False
    leg=legs[0];bounds=pd._dated_bus_bounds(leg);walks=j.get('walks')
    if bounds is None or not isinstance(walks,list) or len(walks)!=2:return False
    a=_walk(walks[0],'access',leg['from_stop_id'],graph);b=_walk(walks[1],'egress',leg['to_stop_id'],graph)
    if a is None or b is None or a[0]!=depart or a[1]>bounds[0][0] or b[0]!=bounds[1][1]:return False
    window=pd._timed_bounds(j,'arrival');egress=timedelta(seconds=b[2])
    return window==(bounds[1][0]+egress,bounds[1][1]+egress) and b[1]==window[1]

def summarize(planned,depart,deadline,bus_transfers):
    """Return a public slot and private source scope, never raw journey/provider data."""
    bad=_slot('unknown',True),None
    scope=None
    try:
        start,due=pd._moment(depart),pd._moment(deadline)
        if start is None or due is None or start>due or type(bus_transfers) is not int or bus_transfers not in (0,1):return bad
        if not isinstance(planned,dict) or planned.get('network')!='bus_only' or type(planned.get('bus_transfers')) is not int or planned['bus_transfers']!=bus_transfers or planned.get('live_requested') is not False:return bad
        if pd._moment(planned.get('depart_at'))!=start or pd._moment(planned.get('arrive_by'))!=due:return bad
        origin,destination=_point(planned.get('origin')),_point(planned.get('destination'))
        if origin is None or destination is None or origin==destination:return bad
        if planned.get('candidate_evidence'):return bad
        live=planned.get('live_evidence')
        if live is not None and (not isinstance(live,dict) or live.get('status')!='not_evaluated' or live.get('legs')):return bad
        coverage=planned.get('coverage');evidence=planned.get('evidence');graph=pd._digest(planned.get('walk_graph_sha256'))
        if not isinstance(coverage,dict) or coverage.get('network_scope')!='bus_only' or type(coverage.get('max_bus_transfers')) is not int or coverage['max_bus_transfers']!=bus_transfers or type(coverage.get('search_truncated')) is not bool:return bad
        partial=coverage['search_truncated']
        if not isinstance(evidence,dict) or set(evidence)!={'bus'} or not isinstance(evidence['bus'],dict) or evidence['bus'].get('mode')!='bus':return bad
        digest=pd._digest(evidence['bus'].get('sha256'));version=pd._version(evidence['bus'].get('feed_version'))
        if not digest or not version or not graph:return bad
        scope=(digest,version,graph);bad=_slot('unknown',True),scope
        journeys=planned.get('journeys');state=planned.get('status')
        if not isinstance(journeys,list) or len(journeys)>3:return bad
        if not journeys:
            if state!='no_route':return bad
            return _slot('partial_no_option' if partial else 'no_supported_option',partial),scope
        if state!='ok' or not all(_candidate(planned,j,start,graph,bus_transfers) for j in journeys):return bad
        decision=pd.assess_point(planned,[],arrive_by=due,live_requested=False)
        assessments=decision.get('candidate_assessments')
        if not isinstance(assessments,list) or len(assessments)!=len(journeys):return bad
        fit=decision.get('recommended_index');inspect=decision.get('inspection_index')
        if type(fit) is int and 0<=fit<len(journeys) and decision.get('state')=='schedule_only':idx,status=fit,'fits_schedule'
        elif fit is None and type(inspect) is int and 0<=inspect<len(journeys) and decision.get('state')=='deadline_estimated_missed':idx,status=inspect,'estimated_late'
        else:return bad
        j=journeys[idx];latest=pd._arrival(j)
        if latest is None or latest<start or (latest<=due)!=(status=='fits_schedule'):return bad
        if status=='estimated_late' and any(pd._arrival(x)<=due for x in journeys):return bad
        seconds=(due-latest).total_seconds()
        if not seconds.is_integer():return bad
        row=next((x for x in assessments if x.get('index')==idx),None)
        if not row or pd._moment(row.get('arrival_latest'))!=latest or row.get('deadline_status')!=('within_schedule_only' if status=='fits_schedule' else 'after_schedule_only'):return bad
        routes=[number for leg in j['legs'] if (number:=_public_number(leg)) is not None]
        return _slot(status,partial,latest,int(seconds),j['transfers'],routes),scope
    except (AttributeError,ValueError,TypeError,KeyError,OverflowError,OSError):return bad
