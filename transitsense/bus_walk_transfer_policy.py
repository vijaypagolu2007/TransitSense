"""Strict dated schedule and mapped different-stop connection gates."""
from __future__ import annotations
from datetime import date,datetime
import math,re,sqlite3,unicodedata
from . import routing,walking
from .map_geometry import inside_bbox
MAX_TRANSFER_M=600
MAX_SNAP_M=30
BUFFER_SECONDS=300
_BASES={'walk_assumed_buffer','gtfs_stricter_or_walk_assumed'}
def _id(v):
    return isinstance(v,str) and bool(v.strip()) and len(v)<=256 and not any(unicodedata.category(c).startswith('C') for c in v)
def _moment(v):
    try:
        if isinstance(v,str):v=datetime.fromisoformat(v)
        return v if isinstance(v,datetime) and v.utcoffset() is not None else None
    except (ValueError,TypeError,OverflowError):return None
def get_stop(conn,id):
    try:
        if not _id(id):return None
        rows=conn.execute('SELECT stop_id,name,lat,lon,parent_station,location_type FROM stops WHERE stop_id=?',(id,)).fetchall()
        if len(rows)!=1:return None
        sid,name,lat,lon,parent,loc=rows[0]
        if sid!=id or loc not in (None,0) or not inside_bbox(lat,lon):return None
        if parent not in (None,'') and not _id(parent):return None
        label=''.join(c for c in name if not unicodedata.category(c).startswith('C')).strip()[:180] if isinstance(name,str) else ''
        return {'stop_id':sid,'name':label or 'Indexed bus stop','lat':float(lat),'lon':float(lon),'parent_station':parent,'location_type':loc}
    except (sqlite3.Error,ValueError,TypeError,OverflowError):return None
def _active(conn,service,day):
    rows=conn.execute('SELECT exception_type FROM calendar_dates WHERE service_id=? AND date=?',(service,day.strftime('%Y%m%d'))).fetchall()
    if any(type(r[0]) is not int or r[0] not in (1,2) for r in rows):return False
    changes={r[0] for r in rows}
    if 2 in changes:return False
    if 1 in changes:return True
    rows=conn.execute('SELECT monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date FROM calendar WHERE service_id=?',(service,)).fetchall()
    if len(rows)!=1:return False
    r=rows[0]
    if any(type(v) is not int or v not in (0,1) for v in r[:7]):return False
    if not all(isinstance(v,str) and re.fullmatch('[0-9]{8}',v) for v in r[7:9]):return False
    try:begin,end=map(date.fromisoformat,r[7:9])
    except ValueError:return False
    return begin<=day<=end and r[day.weekday()]==1
def validate_leg(conn,leg,from_id,to_id,earliest):
    """Return exact indexed dated non-frequency departure/arrival or None."""
    try:
        ready=_moment(earliest)
        if ready is None or not isinstance(leg,dict) or leg.get('mode') not in (None,'bus') or from_id==to_id:return None
        if not _id(from_id) or not _id(to_id) or leg.get('from_stop_id')!=from_id or leg.get('to_stop_id')!=to_id:return None
        if get_stop(conn,from_id) is None or get_stop(conn,to_id) is None:return None
        if dict(conn.execute("SELECT key,value FROM metadata WHERE key='mode'")).get('mode')!='bus':return None
        trip,route=leg.get('trip_id'),leg.get('route_id');a,b=leg.get('from_sequence'),leg.get('to_sequence')
        if not _id(trip) or not _id(route) or type(a) is not int or type(b) is not int or not 0<=a<b:return None
        day=leg.get('service_date')
        if not isinstance(day,str):return None
        day0=date.fromisoformat(day)
        if day0.isoformat()!=day:return None
        rr=conn.execute('SELECT t.route_id,t.service_id,t.direction_id FROM trips t JOIN routes r ON r.route_id=t.route_id WHERE t.trip_id=?',(trip,)).fetchall()
        if len(rr)!=1 or rr[0][0]!=route or not _id(rr[0][1]) or not _active(conn,rr[0][1],day0):return None
        direction=rr[0][2];given=leg.get('direction_id')
        if 'direction_id' not in leg or (direction is not None and (type(direction) is not int or direction not in (0,1))) or given!=direction or (given is not None and type(given) is not int):return None
        if conn.execute('SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1',(trip,)).fetchone() is not None:return None
        if any(leg.get(k) is not None for k in ('departure_window','arrival_window')):return None
        rows=conn.execute('SELECT sequence,stop_id,arrival,departure,timepoint,pickup_type,drop_off_type FROM stop_times WHERE trip_id=? AND sequence BETWEEN ? AND ? ORDER BY sequence LIMIT 4097',(trip,a,b)).fetchall()
        if not 2<=len(rows)<=4096 or rows[0][0:2]!=(a,from_id) or rows[-1][0:2]!=(b,to_id):return None
        if rows[0][5] not in (None,0) or rows[-1][6] not in (None,0):return None
        previous=-1;prior_sequence=-1
        for seq,sid,arr,dep,tp,_,_ in rows:
            if type(seq) is not int or seq<=prior_sequence or not _id(sid) or tp not in (None,0,1):return None
            prior_sequence=seq
            for stamp in (arr,dep):
                if stamp is not None:
                    if type(stamp) is not int or stamp<0 or stamp<previous:return None
                    previous=stamp
        board,alight=rows[0][3],rows[-1][2]
        if type(board) is not int or type(alight) is not int or not 0<=board<=alight:return None
        expected='schedule_approximate' if rows[0][4]==0 or rows[-1][4]==0 else 'schedule'
        if leg.get('timing_basis')!=expected:return None
        depart=datetime.fromtimestamp(routing._midnight(day0)+board,routing.IST);arrival=datetime.fromtimestamp(routing._midnight(day0)+alight,routing.IST)
        if _moment(leg.get('departure'))!=depart or _moment(leg.get('arrival'))!=arrival or depart<ready:return None
        return depart,arrival
    except (sqlite3.Error,AttributeError,ValueError,TypeError,OverflowError,OSError):return None
def _applicable(conn,stop):
    if not isinstance(stop,dict):return None
    current=get_stop(conn,stop.get('stop_id'))
    if current is None:return None
    ids=[current['stop_id']];parent=current['parent_station']
    if parent not in (None,''):
        if parent==ids[0]:return None
        rows=conn.execute('SELECT location_type FROM stops WHERE stop_id=?',(parent,)).fetchall()
        if len(rows)!=1 or rows[0][0]!=1:return None
        ids.append(parent)
    return ids
def transfer_rule(conn,from_stop,to_stop):
    try:
        a,b=_applicable(conn,from_stop),_applicable(conn,to_stop)
        if a is None or b is None or a[0]==b[0]:return None
        sql='SELECT transfer_type,min_transfer_time FROM transfers WHERE from_stop_id IN ('+','.join('?' for _ in a)+') AND to_stop_id IN ('+','.join('?' for _ in b)+') LIMIT 4097'
        rows=conn.execute(sql,(*a,*b)).fetchall()
        if len(rows)>4096:return None
        minimum=0
        for kind,seconds in rows:
            if kind is None:kind=0
            if type(kind) is not int or kind not in (0,1,2):return None
            if seconds is None:
                if kind==2:return None
            elif type(seconds) is not int or seconds<0:return None
            else:minimum=max(minimum,seconds)
        return {'explicit_min_seconds':minimum,'basis':'gtfs_stricter_or_walk_assumed' if rows else 'walk_assumed_buffer'}
    except (sqlite3.Error,AttributeError,TypeError,ValueError,OverflowError):return None
def _requirements(walk,rule,stops=None):
    if not isinstance(walk,dict) or walk.get('type')!='osm_pedestrian_path' or not isinstance(rule,dict):return None
    vals=[walk.get(k) for k in ('mapped_distance_m','mapped_walk_seconds','origin_snap_m','destination_snap_m')]
    if any(type(v) is not int or v<0 for v in vals):return None
    dist,seconds,a,b=vals
    if dist<=0 or seconds!=math.ceil(dist/walking.WALK_MPS) or max(a,b)>MAX_SNAP_M:return None
    path=walk.get('path');ev=walk.get('evidence')
    if not isinstance(path,list) or not 2<=len(path)<=walking.MAX_PATH_POINTS or any(not isinstance(p,dict) or set(p)!={'lat','lon'} or not inside_bbox(p['lat'],p['lon']) for p in path):return None
    segments=[walking.distance_m((x['lat'],x['lon']),(y['lat'],y['lon'])) for x,y in zip(path,path[1:])]
    metres = math.fsum(segments)
    if any(x<=0 or x>5000 for x in segments) or abs(metres-dist)>.51+.02*len(segments):return None
    # The graph timed one unrounded path plus both endpoint offsets.
    # Rounding all three distances first can remove a second of the buffer.
    low, high = max(0, a-.51)+max(0, b-.51), a+b+1.02
    if stops is not None:
        start, end = stops
        x = walking.distance_m((start["lat"], start["lon"]), (path[0]["lat"], path[0]["lon"]))
        y = walking.distance_m((path[-1]["lat"], path[-1]["lon"]), (end["lat"], end["lon"]))
        if max(x,y)>MAX_SNAP_M or abs(x-a)>.51 or abs(y-b)>.51:return None
        low = high = x+y
    if metres+low>MAX_TRANSFER_M+1e-6:return None
    floor = math.ceil((metres+low-1e-6)/walking.WALK_MPS)
    ceiling = math.ceil((metres+.02*len(segments)+high+1e-6)/walking.WALK_MPS)
    graph_seconds = walk.get("graph_elapsed_seconds")
    if graph_seconds is None:
        # Older standalone policy inputs only carry rounded offsets.
        graph_seconds = math.ceil((metres+high)/walking.WALK_MPS)
    if type(graph_seconds) is not int or not floor <= graph_seconds <= ceiling:return None
    if not isinstance(ev,dict) or ev.get('source')!=walking.SOURCE or ev.get('attribution')!=walking.ATTRIBUTION or ev.get('license_url')!=walking.LICENSE_URL:return None
    digest,snapshot=ev.get('sha256'),ev.get('snapshot')
    if not isinstance(digest,str) or not re.fullmatch('[0-9a-f]{64}',digest) or not isinstance(snapshot,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',snapshot):return None
    if digest==walking.SOURCE_SHA256 and snapshot!=walking.SNAPSHOT:return None
    minimum,basis=rule.get('explicit_min_seconds'),rule.get('basis')
    if type(minimum) is not int or minimum<0 or basis not in _BASES or (basis=='walk_assumed_buffer' and minimum!=0):return None
    gap=max(math.ceil((a+b+1)/walking.WALK_MPS),graph_seconds-seconds)
    return {'mapped_walk_seconds':seconds,'assumed_gap_seconds':gap,'buffer_seconds':BUFFER_SECONDS,'explicit_min_seconds':minimum,'min_total_seconds':max(seconds+gap+BUFFER_SECONDS,minimum),'basis':basis}
def required_transfer_seconds(walk,rule):
    try:
        req=_requirements(walk,rule)
        return req['min_total_seconds'] if req is not None else None
    except (TypeError,ValueError,OverflowError,KeyError):return None
def transfer_timing(walk,rule,first_arrival,second_departure,*,stops=None):
    try:
        req=_requirements(walk,rule,stops);a,b=_moment(first_arrival),_moment(second_departure)
        if req is None or a is None or b is None:return None
        total=(b-a).total_seconds()
        if not total.is_integer() or total<req['min_total_seconds']:return None
        remaining=int(total)-req['mapped_walk_seconds']-req['assumed_gap_seconds']
        if remaining<BUFFER_SECONDS:return None
        return {**req,'actual_wait_seconds':remaining,'actual_connection_seconds':int(total)}
    except (TypeError,ValueError,OverflowError,KeyError):return None
