"""Bounded mapped pedestrian paths to exact indexed bus stops, not live service."""
from __future__ import annotations
import math
import re
import sqlite3
from time import monotonic
from . import map_geometry, walking, search_limits
from .stop_board import _public_label
from .walk_to_stops_policy import validate_path

MAX_NEARBY=10
MAX_DISTANCE_M=1800
MAX_SNAP_M=30
MAX_SECONDS=5
MAX_NODE_IDENTITIES=16
MAX_PROOF_QUERIES=12000
NOTE=('Mapped paths from the selected point to exact indexed bus stops only. '
      'The shortlist checks at most ten nearby potentially boardable stops, not every possible stop. '
      'No service availability, actual boarding, entrance, crossing, sidewalk condition or accessibility guarantee. '
      'Snap gaps are unverified and excluded from mapped walk time.')


def _digest(graph):
    try:
        if graph.available is not True:
            return None
        value=graph.source_digest()
        return value if isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) else None
    except (OSError,sqlite3.Error,ValueError,TypeError,RuntimeError,AttributeError):
        return None


def _shortlist(conn,point):
    lat,lon=point['lat'],point['lon']
    # Broad SQL box before true radial distance. Both GTFS existence tests use
    # exact indexed stop/trip/sequence keys. No service date is asserted.
    dy=(MAX_DISTANCE_M+2)/110_500
    dx=dy/max(.1,math.cos(math.radians(lat)))
    rows=conn.execute('''SELECT s.stop_id,s.name,s.lat,s.lon FROM stops s
        WHERE (s.location_type=0 OR s.location_type IS NULL)
          AND s.lat BETWEEN ? AND ? AND s.lon BETWEEN ? AND ?
          AND EXISTS(SELECT 1 FROM stop_times b JOIN trips t ON t.trip_id=b.trip_id JOIN routes r ON r.route_id=t.route_id
            WHERE b.stop_id=s.stop_id AND b.departure IS NOT NULL AND b.departure>=0
              AND (b.pickup_type=0 OR b.pickup_type IS NULL)
              AND EXISTS(SELECT 1 FROM stop_times a JOIN stops d ON d.stop_id=a.stop_id
                WHERE a.trip_id=b.trip_id AND a.sequence>b.sequence
                  AND a.arrival IS NOT NULL AND a.arrival>=b.departure
                  AND (a.drop_off_type=0 OR a.drop_off_type IS NULL)
                  AND (d.location_type=0 OR d.location_type IS NULL)))''',
        (lat-dy,lat+dy,lon-dx,lon+dx))
    candidates=[]
    for sid,name,slat,slon in rows:
        if (not isinstance(sid,str) or not 1<=len(sid)<=256 or any(ord(c)<32 for c in sid)
                or not map_geometry.inside_bbox(slat,slon)):
            continue
        distance=map_geometry.distance_m(lat,lon,slat,slon)
        if distance>MAX_DISTANCE_M:
            continue
        row={'stop_id':sid,'name':_public_label(name) or 'Indexed bus stop',
             'lat':float(slat),'lon':float(slon),'straight_line_m':distance}
        candidates.append(row)
        candidates.sort(key=lambda item:(item['straight_line_m'],item['name'],item['stop_id']))
        # Only one overflow sentinel; keep nearest ten + one internally.
        if len(candidates)>MAX_NEARBY+1:
            candidates.pop()
    return candidates[:MAX_NEARBY],len(candidates)>MAX_NEARBY


def verify_directed_path(graph,walk,origin,stop,digest,*,origin_limit=MAX_SNAP_M,destination_limit=MAX_SNAP_M):
    """Confirm exact directed edges in the current read-only graph, never infer them.

    Return None for an interrupted read or work limit, False for an invalid proof.
    Canonical endpoint snap IDs stay internal. At duplicate coordinates propagate
    all bounded compatible node identities rather than inventing a node join.
    """
    try:
        with graph._open() as conn:
            meta=dict(conn.execute('SELECT key,value FROM metadata'))
            if not walking._valid_metadata(meta) or meta['sha256']!=digest:return False
            start=graph._snap(conn,origin['lat'],origin['lon'],origin_limit)
            end=graph._snap(conn,stop['lat'],stop['lon'],destination_limit)
            path=walk['path']
            if not start or not end or (start[2],start[3])!=(path[0]['lat'],path[0]['lon']) or (end[2],end[3])!=(path[-1]['lat'],path[-1]['lon']):return False
            frontier={start[1]};queries=0
            for i,(old,new) in enumerate(zip(path,path[1:]),1):
                if i % 64 == 1 and search_limits.stopped():
                    return None
                if i==len(path)-1:
                    ids={end[1]}
                else:
                    ids=set()
                    for snap in (0,1):
                        queries+=1
                        if queries>MAX_PROOF_QUERIES:return None
                        rows=conn.execute('SELECT id FROM nodes WHERE snap=? AND lat=? AND lon=? ORDER BY id LIMIT ?',
                                          (snap,new['lat'],new['lon'],MAX_NODE_IDENTITIES+1))
                        ids.update(v[0] for v in rows)
                    if len(ids)>MAX_NODE_IDENTITIES:return None
                if not ids:return False
                expected=walking.distance_m((old['lat'],old['lon']),(new['lat'],new['lon']))
                next_ids=set();keys=sorted(ids);marks=','.join('?' for _ in keys)
                for parent in frontier:
                    queries+=1
                    if queries>MAX_PROOF_QUERIES:return None
                    for dst,length in conn.execute(f'SELECT dst,length_m FROM edges WHERE src=? AND dst IN ({marks})',(parent,*keys)):
                        if type(length) in (int,float) and math.isfinite(length) and length>0 and abs(length-expected)<=.02 and expected<=5000:
                            next_ids.add(dst)
                if not next_ids:return False
                frontier=next_ids
            return end[1] in frontier
    except (OSError, sqlite3.Error):
        # An unreadable edge table cannot prove a disconnected path.
        return None
    except (AttributeError, ValueError, TypeError, OverflowError, KeyError):
        return False


def snap_id(graph, point, limit):
    """Screen out impossible walks before spending a route check. Never a path proof."""
    with graph._open() as conn:
        snap = graph._snap(conn, point["lat"], point["lon"], limit)
    return snap[1] if snap else None


def verified_walk(graph, start, end, digest, *, maximum=MAX_DISTANCE_M,
                  origin_limit=MAX_SNAP_M, destination_limit=MAX_SNAP_M):
    """Return a directed path and whether the independent proof hit its work cap."""
    limits = dict(origin_limit=origin_limit, destination_limit=destination_limit)
    raw = graph.route(start, end, max_distance_m=maximum, max_snap_m=max(limits.values()))
    walk = validate_path(raw, start, end, digest, maximum=maximum, **limits)
    if walk is None:
        return None, bool(getattr(graph, "last_limit", None))
    proof = verify_directed_path(graph, walk, start, end, digest, **limits)
    if proof is not True:
        return None, proof is None
    time_verified_walk(walk, raw)
    return walk, False


def time_verified_walk(walk, raw):
    """Split the validated graph's elapsed time without retiming rounded metres."""
    path = [(p["lat"], p["lon"]) for p in walk["path"]]
    mapped = math.fsum(walking.distance_m(a, b) for a, b in zip(path, path[1:]))
    walk["mapped_walk_seconds"] = min(math.ceil(mapped / walking.WALK_MPS), raw["estimated_seconds"])
    walk["assumed_gap_seconds"] = raw["estimated_seconds"] - walk["mapped_walk_seconds"]


def discover(conn, graph, point, limit):
    """Return indexed board choices even when none has a proven pedestrian path."""
    rows = map_geometry.nearby_stops(conn, **point, limit=limit, radius_m=MAX_DISTANCE_M)
    result = {"status": "ok", "mode": "bus", **point, "radius_m": MAX_DISTANCE_M,
              "candidates": rows, "walking_status": "no_stops", "search_truncated": False}
    if not rows:
        return result
    digest = _digest(graph) if graph is not None else None
    result["walking_status"] = "unavailable"
    if not digest:
        return result
    started = monotonic()
    paths = {}
    try:
        start = snap_id(graph, point, walking.MAX_SNAP_M)
        if start is None:
            result["walking_status"] = "no_pin_snap"
            return result
        for row in rows:
            if search_limits.stopped() or monotonic() - started >= MAX_SECONDS:
                result["search_truncated"] = True
                break
            walk, truncated = verified_walk(graph, point, row, digest, origin_limit=walking.MAX_SNAP_M)
            result["search_truncated"] |= truncated
            if walk:
                paths[row["stop_id"]] = walk
    except (OSError, sqlite3.Error, ValueError, RuntimeError, OverflowError):
        return result
    if _digest(graph) != digest:
        return result
    for row in rows:
        if row["stop_id"] in paths:
            row["walk"] = paths[row["stop_id"]]
    result["walking_status"] = "ok" if paths else "no_supported_paths"
    return result


def find(conn,graph,point,*,limit=5):
    """At most ten bounded graph routes; return graph-derived geometry only."""
    if (not isinstance(point,dict) or not map_geometry.inside_bbox(point.get('lat'),point.get('lon'))
            or type(limit) is not int or not 1<=limit<=5):
        raise ValueError('Choose a map point within Hyderabad and a result limit of one to five.')
    origin={'lat':float(point['lat']),'lon':float(point['lon'])}
    coverage={'nearby_stops_considered':0,'walk_checks':0,'search_truncated':False}
    def answer(status,rows):
        return {'status':status,'origin':origin,'candidates':rows,'coverage':dict(coverage),'note':NOTE}
    started=monotonic()
    digest=_digest(graph)
    if not digest or conn is None:
        return answer('unavailable',[])
    try:
        meta=dict(conn.execute('SELECT key,value FROM metadata'))
        if meta.get('mode')!='bus':
            return answer('unavailable',[])
        shortlist,truncated=_shortlist(conn,origin)
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError):
        return answer('unavailable',[])
    coverage.update(nearby_stops_considered=len(shortlist),search_truncated=truncated)
    qualified=[]
    for stop in shortlist:
        if monotonic()-started>=MAX_SECONDS:
            coverage['search_truncated']=True
            break
        coverage['walk_checks']+=1
        try:
            raw=graph.route(origin,stop,max_distance_m=MAX_DISTANCE_M,max_snap_m=MAX_SNAP_M)
            if getattr(graph, "last_limit", None):
                coverage['search_truncated']=True
            walk=validate_path(raw,origin,stop,digest)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,RuntimeError,OverflowError):
            walk=None
        if walk is not None:
            verified=verify_directed_path(graph,walk,origin,stop,digest)
            if verified is True:
                qualified.append({**stop,'walk':walk})
            elif verified is None:
                coverage['search_truncated']=True
    if _digest(graph)!=digest:
        coverage['search_truncated']=True
        return answer('unavailable',[])
    qualified.sort(key=lambda item:(item['walk']['mapped_distance_m'],item['name'],item['stop_id']))
    if qualified:
        return answer('ok',qualified[:limit])
    return answer('partial_no_supported_paths' if coverage['search_truncated'] else 'no_supported_paths',[])
