"""Bounded point-to-point Bus + Walk using exact schedule and directed paths.

This isolated schedule-only scope neither relocates points nor infers walking
connections. Unknown entrance/stop snap gaps are budgeted, never drawn.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import math
import sqlite3
import unicodedata
from time import monotonic

from . import auto_walking_transfer, map_geometry, routing, walking, search_limits
from .bus_walk_transfer_policy import get_stop, transfer_rule, transfer_timing, validate_leg
from .walk_to_stops import _digest, verify_directed_path, time_verified_walk
from .walk_to_stops_policy import validate_path
from .walking_bus_transfer import _LEG_FIELDS, _moment, _scope

MAX_NEARBY = 10
MAX_SCREEN_CANDIDATES = 30
MAX_SNAP_PROBES = 134  # 2*(30+1) endpoint probes + 3*12*2 change probes
MAX_STOPS_PER_SIDE = 3
MAX_SQL_STOPS = 5000
MAX_PAIR_CHECKS = 3
MAX_GRAPH_CALLS = 24
MAX_SECONDS = 15.0
MAX_ACCESS_M = 1800
MAX_TRANSFER_M = 600
MAX_SNAP_M = 30
LIMIT = 3
NOTE = (
    "Bounded schedule-only Bus + Walk comparison: direct or one mapped different-stop "
    "bus change. The original endpoints are never moved. Mapped paths follow directed "
    "OpenStreetMap graph edges; snap gaps are not drawn or verified and separately "
    "budgeted in timing. Gates, crossings, actual service, and accessibility are not "
    "guaranteed. Search is not exhaustive; no live availability is inferred."
)


def _point(value):
    if not isinstance(value, dict) or not map_geometry.inside_bbox(value.get('lat'), value.get('lon')):
        return None
    label = value.get('name', 'Map point')
    if not isinstance(label, str) or not 1 <= len(label) <= 160 or any(
            unicodedata.category(c).startswith('C') or c in '<>' for c in label):
        return None
    return {'lat': float(value['lat']), 'lon': float(value['lon']), 'name': label}


def _distance(a, b):
    return walking.distance_m((a['lat'], a['lon']), (b['lat'], b['lon']))


class _Budget:
    def __init__(self):
        self.begin = monotonic()
        self.reasons = []
        self.shortlists = {}
        self.graph_calls = 0
        self.proof_checks = 0
        self.nested_graph_checks = 0
        self.pair_checks = 0
        self.snap_probes = 0
        self.snap_cache_hits = 0
        self.snap_screen_rejections = 0

    def truncate(self, reason):
        if reason not in self.reasons:
            self.reasons.append(reason)

    def allow(self):
        reason = search_limits.stopped()
        if reason:
            self.truncate(reason)
            return False
        if monotonic() - self.begin >= MAX_SECONDS:
            self.truncate('soft_time_budget')
            return False
        return True


class _BudgetGraph:
    """Count graph calls across access/egress and all nested auto planners."""
    def __init__(self, graph, budget, digest=None):
        self.graph, self.budget = graph, budget
        self.digest = digest
        self.snap_cache = {}

    def __getattr__(self, name):
        return getattr(self.graph, name)

    def route(self, *args, **kwargs):
        if not self.budget.allow():
            return None
        if self.budget.graph_calls >= MAX_GRAPH_CALLS:
            self.budget.truncate('graph_call_cap')
            return None
        self.budget.graph_calls += 1
        answer = self.graph.route(*args, **kwargs)
        if answer is None and getattr(self.graph, "last_limit", None):
            self.budget.truncate(self.graph.last_limit)
        return answer if self.budget.allow() else None

    def _eligible_snap(self, point, limit=MAX_SNAP_M):
        """Only a preliminary nearest-node observation; never path evidence."""
        key=point['lat'],point['lon'],limit
        if not self.budget.allow():
            return None
        if key in self.snap_cache:
            self.budget.snap_cache_hits+=1
            return self.snap_cache[key]
        if self.budget.snap_probes>=MAX_SNAP_PROBES:
            self.budget.truncate('snap_probe_cap')
            return None
        self.budget.snap_probes+=1
        try:
            with self.graph._open() as conn:
                meta=dict(conn.execute('SELECT key,value FROM metadata'))
                if not walking._valid_metadata(meta) or meta['sha256']!=self.digest:
                    self.budget.truncate('snap_screen_source_unavailable')
                    return None
                snap=self.graph._snap(conn,*key)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,AttributeError,RuntimeError,OverflowError):
            self.budget.truncate('snap_screen_source_unavailable')
            return None
        if not self.budget.allow():
            return None
        # False denotes absent snap; None denotes an unavailable probe.
        answer=False if snap is None else snap[1]
        self.snap_cache[key]=answer
        return answer

    def screen_pair(self,a,b,origin_limit=MAX_SNAP_M,destination_limit=MAX_SNAP_M):
        first=self._eligible_snap(a, origin_limit);last=self._eligible_snap(b, destination_limit)
        result=first is not None and last is not None and first is not False and last is not False and first!=last
        if not result:self.budget.snap_screen_rejections+=1
        return result


def _shortlist(conn, point, direction, budget, snap_screening=False, *, include_headways=False, preferred=None):
    """Directional exact indexed stop shortlist, not geometrically nearest alone."""
    if not budget.allow():
        return []
    if direction == 'access':
        gate = ('a.departure IS NOT NULL AND a.departure>=0 AND COALESCE(a.pickup_type,0)=0 '
                'AND EXISTS(SELECT 1 FROM stop_times b JOIN stops p ON p.stop_id=b.stop_id '
                'WHERE b.trip_id=a.trip_id AND b.sequence>a.sequence AND b.arrival>=a.departure '
                'AND COALESCE(b.drop_off_type,0)=0 AND COALESCE(p.location_type,0)=0)')
    else:
        gate = ('a.arrival IS NOT NULL AND a.arrival>=0 AND COALESCE(a.drop_off_type,0)=0 '
                'AND EXISTS(SELECT 1 FROM stop_times b JOIN stops p ON p.stop_id=b.stop_id '
                'WHERE b.trip_id=a.trip_id AND b.sequence<a.sequence AND b.departure>=0 '
                'AND b.departure<=a.arrival AND COALESCE(b.pickup_type,0)=0 AND COALESCE(p.location_type,0)=0)')
    dy = (MAX_ACCESS_M + 2) / 110_500
    dx = dy / max(.1, math.cos(math.radians(point['lat'])))
    sql = ('SELECT s.stop_id,s.lat,s.lon FROM stops s WHERE COALESCE(s.location_type,0)=0 '
           'AND s.lat BETWEEN ? AND ? AND s.lon BETWEEN ? AND ? AND EXISTS('
           'SELECT 1 FROM stop_times a JOIN trips t ON t.trip_id=a.trip_id '
           'JOIN routes r ON r.route_id=t.route_id WHERE a.stop_id=s.stop_id AND '
           + ('' if include_headways else 'NOT EXISTS(SELECT 1 FROM frequencies f WHERE f.trip_id=t.trip_id) AND ') + gate +
           ')')
    bounds = (point['lat']-dy, point['lat']+dy, point['lon']-dx, point['lon']+dx)
    rows = conn.execute(sql + ' ORDER BY s.stop_id LIMIT ?', (*bounds, MAX_SQL_STOPS+1)).fetchall()
    if len(rows) > MAX_SQL_STOPS:
        budget.truncate(direction+'_sql_cap')
        # An arbitrary prefix cannot stand in for the nearest stops. The
        # selected platform is independently identifiable by primary key.
        if not preferred or not budget.allow():
            return []
        rows = conn.execute(sql + ' AND s.stop_id=? LIMIT 1', (*bounds, preferred)).fetchall()
    ranked = []
    for sid, lat, lon in rows:
        if not map_geometry.inside_bbox(lat, lon):
            continue
        distance = _distance(point, {'lat': lat, 'lon': lon})
        if distance <= MAX_ACCESS_M:
            ranked.append((distance, sid))
    # A selected, eligible identity must survive the cap even in a cluster of
    # more than thirty stops at exactly the same coordinates.
    ranked.sort(key=lambda pair: (pair[1] != preferred, *pair))
    shortlist_limit=MAX_SCREEN_CANDIDATES if snap_screening else MAX_NEARBY
    if len(ranked) > shortlist_limit:
        budget.truncate(direction+'_shortlist_cap')
    return [sid for _, sid in ranked[:shortlist_limit]]


def _geometry_exact(path, a, b, proof, maximum, origin_limit=MAX_SNAP_M, destination_limit=MAX_SNAP_M):
    if not isinstance(path, list) or len(path) < 2:
        return False
    gaps = (_distance(a, path[0]), _distance(b, path[-1]))
    if (gaps[0] > origin_limit or gaps[1] > destination_limit or any(abs(expected - proof[key]) > .51
            for expected, key in zip(gaps, ('origin_snap_m', 'destination_snap_m')))):
        return False
    metres = math.fsum(_distance(x, y) for x, y in zip(path, path[1:]))
    return metres + sum(gaps) <= maximum


def _endpoints(conn, graph, point, direction, digest, budget, snap_screening=False,
               point_limit=MAX_SNAP_M, selected=None):
    limits = dict(origin_limit=point_limit if direction == "access" else MAX_SNAP_M,
                  destination_limit=point_limit if direction == "egress" else MAX_SNAP_M)
    candidates = []
    preferred = selected.get("stop_id") if selected is not None else None
    pending = _shortlist(conn, point, direction, budget, snap_screening, preferred=preferred)
    budget.shortlists[direction] = len(pending)
    eligible=0
    for sid in pending:
        if not budget.allow():
            break
        if len(candidates) >= MAX_STOPS_PER_SIDE:
            budget.truncate(direction+'_proof_candidate_cap')
            break
        stop = get_stop(conn, sid)
        if stop is None:
            continue
        a, b = (point, stop) if direction == 'access' else (stop, point)
        exact=(point['lat'],point['lon'])==(stop['lat'],stop['lon'])
        # A named platform cannot become another co-located zero-length
        # endpoint. Keep distinct platforms reachable by a proven walk.
        if exact and selected is not None and ("metro_stop_id" in selected or
                                                preferred is not None and preferred != sid):
            continue
        if snap_screening:
            if not exact and not graph.screen_pair(a,b,**limits):
                continue
            if eligible>=MAX_NEARBY:
                budget.truncate(direction+'_snap_eligible_cap')
                break
            eligible+=1
        if exact:
            # An exact indexed point is itself a boarding/alighting coordinate,
            # not a pedestrian route. No snap, connector, entrance or access
            # claim and no map line. Directional eligibility was checked above.
            _,meta=_scope(conn)
            if meta is None:
                continue
            fields={'type':'exact_indexed_stop','path':[], 'mapped_distance_m':0,'mapped_walk_seconds':0,
                    'origin_snap_m':0,'destination_snap_m':0,'evidence':{'source':meta.get('source','Local GTFS index'),
                    'feed_version':meta['feed_version'],'sha256':meta['sha256'],'stop_id':sid,
                    'coordinate_basis':'exact_indexed_stop_coordinate'}}
            zero=_walk_fields(fields,a,b,0,0)
            zero['timing_basis']='exact_indexed_stop_coordinate'
            zero['note']='The selected point exactly matches the indexed stop coordinates. No pedestrian path, physical entrance/access or actual boarding is verified.'
            candidates.append((stop,zero))
            continue
        raw = graph.route(a, b, max_distance_m=MAX_ACCESS_M, max_snap_m=max(limits.values()))
        proof = validate_path(raw, a, b, digest, **limits)
        if proof is None or not _geometry_exact(proof['path'], a, b, proof, MAX_ACCESS_M, **limits):
            continue
        if not budget.allow():
            break
        budget.proof_checks+=1
        verified = verify_directed_path(graph, proof, a, b, digest, **limits)
        if verified is None:
            budget.truncate(direction+'_graph_proof_cap')
        if verified is not True or not budget.allow():
            continue
        if selected is not None:
            time_verified_walk(proof, raw)
            candidates.append((stop, _walk_fields(proof, a, b, raw["estimated_seconds"],
                                                   proof["assumed_gap_seconds"])))
            continue
        mapped = proof['mapped_walk_seconds']
        gap = math.ceil((proof['origin_snap_m'] + proof['destination_snap_m'] + 1) / walking.WALK_MPS)
        elapsed = max(raw['estimated_seconds'], mapped + gap)
        candidates.append((stop, _walk_fields(proof, a, b, elapsed, elapsed-mapped)))
    return sorted(candidates, key=lambda item:(item[1]['elapsed_seconds'], item[1]['mapped_distance_m'], item[0]['stop_id']))


def _walk_fields(proof, a, b, elapsed, gap):
    return {**proof, 'from': a, 'to': b, 'distance_m': proof['mapped_distance_m'],
            'estimated_seconds': proof['mapped_walk_seconds'], 'assumed_gap_seconds': gap,
            'elapsed_seconds': elapsed, 'timing_basis':'mapped_walk_estimate',
            'station_access_allowance_seconds': 0,
            'note': ('Mapped outdoor pedestrian path (no invented connector); an assumed '
                     'endpoint-gap time is included in elapsed timing. Gaps, entrances, '
                     'accessibility and current conditions are unverified.')}


def _timed_walk(fields, kind, depart):
    end = depart + timedelta(seconds=fields['elapsed_seconds'])
    return {**fields, 'kind': kind, 'departure': depart.isoformat(), 'arrival': end.isoformat()}, end


def _clean_leg(leg):
    return {**{k:leg[k] for k in _LEG_FIELDS if k in leg}, 'mode':'bus'}


def _build_journey(conn, graph, raw, first_stop, last_stop, access, egress,
                   start, ready, deadline, digest, meta, allow_transfer, budget):
    if not isinstance(raw,dict) or not isinstance(raw.get('legs'),list):
        return None
    legs=raw['legs']
    if len(legs) not in (1,2) or len(legs)==2 and not allow_transfer:
        return None
    if any(not isinstance(l,dict) for l in legs):
        return None
    first_to = legs[0].get('to_stop_id')
    first = validate_leg(conn,legs[0],first_stop['stop_id'],first_to,ready)
    if first is None:
        return None
    transfer = None
    aw, _ = _timed_walk(access, 'access', start)
    walks = [aw]
    if len(legs)==1:
        if first_to!=last_stop['stop_id']:
            return None
        bus_arrival = first[1]
    else:
        if legs[0].get('trip_id')==legs[1].get('trip_id'):
            return None
        transfer_from = get_stop(conn, first_to)
        transfer_to = get_stop(conn, legs[1].get('from_stop_id'))
        if transfer_from is None or transfer_to is None:
            return None
        if len({first_stop['stop_id'],last_stop['stop_id'],transfer_from['stop_id'],transfer_to['stop_id']}) != 4:
            return None
        last = validate_leg(conn,legs[1],transfer_to['stop_id'],last_stop['stop_id'],first[1])
        rule = transfer_rule(conn,transfer_from,transfer_to)
        raw_walks=raw.get('walks')
        if not isinstance(raw_walks,list) or len(raw_walks)!=1 or not isinstance(raw_walks[0],dict) or last is None:
            return None
        walk=raw_walks[0]
        timing = transfer_timing(walk,rule,first[1],last[0],stops=(transfer_from,transfer_to))
        tr=raw.get('transfer')
        if (timing is None or not isinstance(tr,dict) or tr.get('kind')!='walking_stop_change'
                or tr.get('from_stop_id')!=transfer_from['stop_id'] or tr.get('to_stop_id')!=transfer_to['stop_id']
                or any(tr.get(k)!=v for k,v in timing.items()) or walk['evidence'].get('sha256')!=digest):
            return None
        if not _geometry_exact(walk['path'],transfer_from,transfer_to,walk,MAX_TRANSFER_M):
            return None
        if not budget.allow():
            return None
        budget.proof_checks+=1
        verified=verify_directed_path(graph,walk,transfer_from,transfer_to,digest)
        if verified is None:
            budget.truncate('transfer_graph_proof_cap')
        if verified is not True or not budget.allow():
            return None
        proof={k:walk[k] for k in ('type','path','mapped_distance_m','mapped_walk_seconds','origin_snap_m','destination_snap_m','evidence')}
        if "graph_elapsed_seconds" in walk:
            proof["graph_elapsed_seconds"] = walk["graph_elapsed_seconds"]
        elapsed=timing['mapped_walk_seconds']+timing['assumed_gap_seconds']
        tw,_=_timed_walk(_walk_fields(proof,transfer_from,transfer_to,elapsed,timing['assumed_gap_seconds']), 'transfer',first[1])
        walks.append(tw)
        transfer={'kind':'walking_stop_change','from_stop_id':transfer_from['stop_id'],
                  'to_stop_id':transfer_to['stop_id'],'from_mode':'bus','to_mode':'bus',
                  'station_access_allowance_seconds':0,**timing,
                  'note':'Mapped stop change with a five-minute assumed buffer or stricter indexed minimum.'}
        bus_arrival=last[1]
    ew,arrival = _timed_walk(egress,'egress',bus_arrival)
    walks.append(ew)
    if arrival>start+timedelta(seconds=routing.SEARCH_SECONDS):
        return None
    stamp=arrival.isoformat()
    deadline_status=('not_requested' if deadline is None else
                     'schedule_suggests_within_deadline' if arrival<=deadline else 'schedule_suggests_after_deadline')
    result={'mode':'bus','legs':[_clean_leg(l) for l in legs],'walks':walks,
            'depart_at':start.isoformat(),'arrival':stamp,'arrival_window':[stamp,stamp],
            'transfers':len(legs)-1,'route_validity':'static_network_with_verified_walking_transfer' if transfer else 'static_network_and_mapped_walk_supported',
            'timing_basis':'schedule_approximate' if any(l.get('timing_basis')=='schedule_approximate' for l in legs) else 'schedule',
            'scheduled_deadline_status':deadline_status,'deadline':{'arrive_by':deadline.isoformat() if deadline else None,'status':deadline_status,'note':'Schedule and mapped walking estimate, including assumed gap time; not guaranteed.'},
            'evidence':{'bus':meta},'live_status':'not_evaluated',
            'total_walk_distance_m':sum(w['mapped_distance_m'] for w in walks),
            'total_walk_estimated_seconds':sum(w['mapped_walk_seconds'] for w in walks),
            'total_assumed_gap_seconds':sum(w['assumed_gap_seconds'] for w in walks),
            'total_station_access_allowance_seconds':0}
    if transfer is not None:
        result['transfer']=transfer
    return result


def _signature(j):
    return tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in j['legs'])


def _rank(j):
    return datetime.fromisoformat(j['arrival']),j['transfers'],j['total_walk_estimated_seconds'],_signature(j)


def _pair_has_direct(conn,a,b):
    """Cheap order/boarding feasibility only, never a dated service claim."""
    return conn.execute('''SELECT 1 FROM stop_times x JOIN stop_times y
        ON x.trip_id=y.trip_id AND x.sequence<y.sequence
        JOIN trips t ON t.trip_id=x.trip_id JOIN routes r ON r.route_id=t.route_id
        WHERE x.stop_id=? AND y.stop_id=? AND x.departure>=0 AND y.arrival>=x.departure
        AND COALESCE(x.pickup_type,0)=0 AND COALESCE(y.drop_off_type,0)=0
        AND NOT EXISTS(SELECT 1 FROM frequencies f WHERE f.trip_id=t.trip_id) LIMIT 1''',
        (a['stop_id'],b['stop_id'])).fetchone() is not None


def plan(conn,graph,origin,destination,depart,deadline=None,*,allow_transfer=True,snap_screening=False,
         endpoint_limits=(MAX_SNAP_M, MAX_SNAP_M), selected_endpoints=None):
    """Plan fixed points using a bounded sample of verified exact-stop pairs.

    Inputs are timezone-aware datetimes and selected coordinates. At most
    three pairs are checked; in-flight calls can cross the soft cutoff.
    """
    start,by=_moment(depart),_moment(deadline)
    origin,destination=_point(origin),_point(destination)
    budget=_Budget();meta={};digest=None
    coverage={'network_scope':'bus_only','candidate_access_count':0,'candidate_egress_count':0,'direct_pair_prefilters':0,
              'max_nearby_per_side':MAX_NEARBY,'max_proof_candidates_per_side':MAX_STOPS_PER_SIDE,
              'max_access_egress_m':MAX_ACCESS_M,'max_access_snap_m':MAX_SNAP_M,
              'max_transfer_m':MAX_TRANSFER_M,'max_transfer_snap_m':MAX_SNAP_M,
              'max_pair_checks':MAX_PAIR_CHECKS,'max_graph_calls':MAX_GRAPH_CALLS,'soft_budget_seconds':MAX_SECONDS}
    if snap_screening is True:
        coverage.update({'snap_screening':True,'max_snap_screen_candidates_per_side':MAX_SCREEN_CANDIDATES,'max_snap_probes':MAX_SNAP_PROBES})

    def answer(status,rows=(),reason=None):
        rows=list(rows)
        return {'status':status,'journeys':rows,'selected':0 if rows else None,
                'recommended_index':next((i for i,j in enumerate(rows) if j['scheduled_deadline_status']!='schedule_suggests_after_deadline'),None),
                'origin':origin,'destination':destination,'depart_at':start.isoformat() if start else None,
                'arrive_by':by.isoformat() if by else None,'evidence':{'bus':meta} if meta else {},'walk_graph_sha256':digest,
                'network':'bus_only','allow_transfer':allow_transfer,'timing_scope':'published_schedule_and_mapped_walk_estimates',
                'live_requested':False,'live_status':'not_evaluated','live_evidence':{'status':'not_evaluated','legs':[]},
                'saved_profile':False,'coverage':{**coverage,'directional_shortlists':budget.shortlists,'pair_checks':budget.pair_checks,'graph_calls':budget.graph_calls,
                  'search_truncated':bool(budget.reasons),'truncation_reasons':list(budget.reasons),
                  'graph_route_calls':budget.graph_calls,'independent_directed_proof_checks':budget.proof_checks,
                  'nested_transfer_graph_checks':budget.nested_graph_checks,
                  **({'snap_probes':budget.snap_probes,'snap_cache_hits':budget.snap_cache_hits,'snap_screen_rejections':budget.snap_screen_rejections} if snap_screening is True else {}),
                  'elapsed_seconds':round(monotonic()-budget.begin,3)},'notes':[NOTE],**({'reason':reason} if reason else {})}

    if (not isinstance(endpoint_limits, tuple) or len(endpoint_limits) != 2
            or any(x not in (MAX_SNAP_M, walking.MAX_SNAP_M) for x in endpoint_limits)
            or type(allow_transfer) is not bool or type(snap_screening) is not bool or start is None or origin is None or destination is None
            or (origin['lat'],origin['lon'])==(destination['lat'],destination['lon'])
            or deadline is not None and (by is None or by<=start or by-start>timedelta(hours=24))):
        return answer('invalid_request',reason='Choose distinct Hyderabad points, a dated departure and optional later deadline within one day.')
    digest=_digest(graph)
    if conn is None or digest is None:
        return answer('unavailable',reason='Local walking graph or indexed bus schedule unavailable.')
    wrapped=_BudgetGraph(graph,budget,digest)
    try:
        scope,meta0=_scope(conn)
        if scope is None:
            return answer('unavailable',reason='Local bus schedule provenance unavailable.')
        meta=meta0
        def same_scope():
            return _scope(conn)[0]==scope and _digest(graph)==digest
        if endpoint_limits != (MAX_SNAP_M, MAX_SNAP_M):
            coverage.update(max_origin_snap_m=endpoint_limits[0], max_destination_snap_m=endpoint_limits[1])
        selected_from, selected_to = selected_endpoints or (None, None)
        access = _endpoints(conn, wrapped, origin, 'access', digest, budget, snap_screening,
                            endpoint_limits[0], selected_from)
        egress = _endpoints(conn, wrapped, destination, 'egress', digest, budget, snap_screening,
                            endpoint_limits[1], selected_to) if budget.allow() else []
        coverage['candidate_access_count']=len(access);coverage['candidate_egress_count']=len(egress)
        if not same_scope():
            return answer('unavailable',reason='Local source changed; all candidates discarded.')
        all_pairs=[(a,b,aw,ew) for a,aw in access for b,ew in egress if a['stop_id']!=b['stop_id']]
        all_pairs.sort(key=lambda p:(p[2]['elapsed_seconds']+p[3]['elapsed_seconds'],p[0]['stop_id'],p[1]['stop_id']))
        through,change=[],[]
        for pair in all_pairs:
            if not budget.allow():
                break
            coverage['direct_pair_prefilters']+=1
            (through if _pair_has_direct(conn,pair[0],pair[1]) else change).append(pair)
        # Reserve one slot for each branch before filling the rest. This
        # avoids spending every pair check on the closest but nonconnecting
        # boarding/arrival area, without treating a static join as proof.
        pairs=through[:1]+(change[:1] if allow_transfer else [])+through[1:]+(change[1:] if allow_transfer else [])
        if len(pairs)>MAX_PAIR_CHECKS:
            budget.truncate('stop_pair_cap')
        unique={}
        for a,b,aw,ew in pairs[:MAX_PAIR_CHECKS]:
            if not budget.allow():
                break
            if not same_scope():
                return answer('unavailable',reason='Local source changed; all candidates discarded.')
            ready=start+timedelta(seconds=aw['elapsed_seconds'])
            adjusted=by-timedelta(seconds=ew['elapsed_seconds']) if by else None
            if adjusted is not None and adjusted<=ready:
                adjusted=None
            budget.pair_checks+=1
            try:
                if allow_transfer:
                    raw=auto_walking_transfer.plan(conn,wrapped,a['stop_id'],b['stop_id'],ready,adjusted,**({'snap_screening':True} if snap_screening else {}))
                else:
                    raw=routing.plan_journeys(conn,a['stop_id'],b['stop_id'],ready,max_transfers=0,limit=LIMIT)
            except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,AttributeError,OverflowError,IndexError):
                if not same_scope():
                    return answer('unavailable',reason='Local source changed; all candidates discarded.')
                budget.truncate('pair_search_unavailable')
                continue
            if not same_scope():
                return answer('unavailable',reason='Local source changed; all candidates discarded.')
            if not budget.allow():
                break
            if not isinstance(raw,dict) or raw.get('status') not in ('ok','no_route','partial_no_option'):
                budget.truncate('pair_search_unavailable')
                continue
            child_cov=raw.get('coverage',{})
            if allow_transfer and isinstance(child_cov,dict) and type(child_cov.get('graph_checks')) is int and 0<=child_cov['graph_checks']<=auto_walking_transfer.MAX_GRAPH_CHECKS:
                budget.nested_graph_checks+=child_cov['graph_checks']
            if raw.get('status')=='partial_no_option' or isinstance(child_cov,dict) and child_cov.get('search_truncated') is True:
                budget.truncate('nested_pair_partial')
            child_rows=raw.get('journeys',[])
            if not isinstance(child_rows,list):
                budget.truncate('pair_search_unavailable')
                continue
            if len(child_rows)>=LIMIT:
                budget.truncate('pair_output_cap')
            for candidate in child_rows[:LIMIT]:
                if not budget.allow():
                    break
                try:
                    journey=_build_journey(conn,wrapped,candidate,a,b,aw,ew,start,ready,by,digest,meta,allow_transfer,budget)
                except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,AttributeError,OverflowError,IndexError):
                    if not same_scope():
                        return answer('unavailable',reason='Local source changed; all candidates discarded.')
                    journey=None
                if journey is None:
                    budget.truncate('unsupported_candidate_proof')
                    continue
                key=_signature(journey)
                if key not in unique or _rank(journey)<_rank(unique[key]):
                    unique[key]=journey
        if not same_scope():
            return answer('unavailable',reason='Local source changed; all candidates discarded.')
        budget.allow()
        ordered=sorted(unique.values(),key=_rank)
        selected=[]
        for kind in (0,1):
            candidate=next((j for j in ordered if j['transfers']==kind),None)
            if candidate is not None:
                selected.append(candidate)
        selected.extend(j for j in ordered if j not in selected)
        if len(selected)>LIMIT:
            budget.truncate('output_candidate_cap')
        selected=sorted(selected[:LIMIT],key=_rank)
        if selected:
            return answer('ok',selected)
        if not access or not egress:
            side = 'starting point' if not access else 'destination'
            direction = 'access' if not access else 'egress'
            reason = ('No eligible indexed bus stop was found near the ' if not budget.shortlists.get(direction)
                      else 'No directed pedestrian path or exact indexed stop was confirmed at the ')
            reason += side + '. Choose a mapped access point or an exact stop.'
        elif not through and not allow_transfer:
            reason = 'No direct trip connects the checked stop IDs in this direction. Try enabling changes or choose different stops.'
        else:
            reason = 'No qualifying departure or permitted connection was confirmed in the next 24 hours. Try a different date or departure time.'
        if budget.reasons:
            reason = 'Search incomplete; other journeys may exist. ' + reason
        return answer('partial_no_option' if budget.reasons else 'no_route',reason=reason)
    except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,AttributeError,OverflowError,IndexError):
        return answer('unavailable',reason='Local schedule or mapped walking proof could not be completed.')
