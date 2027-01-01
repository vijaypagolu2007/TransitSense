"""Independent SQL checks for fictional schedule, walking and shape fixtures."""
import math
import struct
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
WEEKDAYS = ('monday','tuesday','wednesday','thursday','friday','saturday','sunday')


def midnight(day):
    return datetime(day.year, day.month, day.day, tzinfo=IST)


def active_services(conn, day):
    """Independent inclusive calendar and add/remove exception lookup."""
    stamp = day.strftime('%Y%m%d')
    weekday = WEEKDAYS[day.weekday()]
    active = {r[0] for r in conn.execute(
        f'SELECT service_id FROM calendar WHERE start_date <= ? AND end_date >= ? AND {weekday}=1',
        (stamp,stamp))}
    for ident,kind in conn.execute('SELECT service_id,exception_type FROM calendar_dates WHERE date=?',(stamp,)):
        if kind==1:
            active.add(ident)
        elif kind==2:
            active.discard(ident)
    return active


def point(conn, trip, seq):
    return conn.execute('SELECT * FROM stop_times WHERE trip_id=? AND sequence=?',(trip,seq)).fetchone()


def seconds_since(dt, base):
    return (dt-base).total_seconds()


def parse_time(s):
    if not s:
        raise ValueError('missing timestamp')
    value = datetime.fromisoformat(s)
    if value.tzinfo is None:
        raise ValueError('naive timestamp')
    return value.astimezone(IST)


def validate_leg(conn, leg, requested):
    """Compare each returned leg to independent SQL source rows.

    For frequencies, validate aligned exact schedules or time windows, not
    whether a vehicle actually arrives at the prediction.
    """
    tid = leg['trip_id']
    trip = conn.execute('SELECT route_id,service_id FROM trips WHERE trip_id=?',(tid,)).fetchone()
    if not trip:
        raise ValueError('unknown trip '+tid)
    if trip['route_id'] != leg['route_id']:
        raise ValueError('trip/route mismatch')
    a,b = point(conn,tid,leg['from_sequence']), point(conn,tid,leg['to_sequence'])
    if a is None or b is None or a['sequence'] >= b['sequence']:
        raise ValueError('absent or reversed stop sequence')
    if (a['stop_id'],b['stop_id']) != (leg['from_stop_id'],leg['to_stop_id']):
        raise ValueError('stop/sequence mismatch')
    if a['pickup_type'] not in (None,0) or b['drop_off_type'] not in (None,0):
        raise ValueError('prohibited pickup/drop-off')
    if a['departure'] is None or b['arrival'] is None or b['arrival'] < a['departure']:
        raise ValueError('missing/reversed source timing')

    basis = leg['timing_basis']
    estimates = basis=='frequency_estimated'
    if estimates:
        if leg['departure'] is not None or leg['arrival'] is not None:
            raise ValueError('estimated frequency fabricated exact timestamps')
        d0,d1 = map(parse_time,leg['departure_window'])
        a0,a1 = map(parse_time,leg['arrival_window'])
        if not d0 <= d1 or not a0 <= a1:
            raise ValueError('reversed time bounds')
        if d0 < requested:
            raise ValueError('departure window begins before request')
        dur = b['arrival']-a['departure']
        if seconds_since(a0,d0)!=dur or seconds_since(a1,d1)!=dur:
            raise ValueError('frequency window not consistent with source offsets')
        dep,arr = d0,a1
    else:
        dep,arr = parse_time(leg['departure']),parse_time(leg['arrival'])
        if dep < requested or arr < dep:
            raise ValueError('journey departs too early or arrives before departure')

    # The planner must state the exact service day; validate that claim
    # instead of searching for a different day that makes the answer fit.
    day = date.fromisoformat(leg['service_date'])
    frequency_rows = list(conn.execute('SELECT * FROM frequencies WHERE trip_id=?',(tid,)))
    verified = False
    for day in (day,):
        if trip['service_id'] not in active_services(conn,day):
            continue
        base = midnight(day)
        if basis in ('schedule','schedule_approximate') and not frequency_rows:
            if dep == base+timedelta(seconds=a['departure']) and arr == base+timedelta(seconds=b['arrival']):
                if basis=='schedule' and (a['timepoint']==0 or b['timepoint']==0):
                    raise ValueError('estimated timepoint marked exact')
                verified=True
        elif basis in ('frequency_exact','frequency_estimated','schedule_approximate'):
            first = conn.execute('SELECT departure FROM stop_times WHERE trip_id=? ORDER BY sequence LIMIT 1',(tid,)).fetchone()
            if not first or first[0] is None:
                continue
            origin_offset = a['departure']-first[0]
            start = seconds_since(dep,base)-origin_offset
            for freq in frequency_rows:
                if not freq['start_time'] <= start < freq['end_time']:
                    continue
                if basis!='frequency_estimated':
                    if (basis=='schedule_approximate') != (a['timepoint']==0 or b['timepoint']==0):
                        raise ValueError('frequency timing basis contradicts source timepoint')
                    if freq['exact_times']==1 and (start-freq['start_time'])%freq['headway_secs']==0 and seconds_since(arr,dep)==b['arrival']-a['departure']:
                        verified=True
                else:
                    latest = seconds_since(d1,base)-origin_offset
                    if freq['exact_times']==0 and latest<=freq['end_time'] and seconds_since(d1,d0)<=freq['headway_secs']:
                        verified=True
    if not verified:
        raise ValueError('timing not verified against active source service/frequency')
    return dep,arr


def _metres(a, b):
    lat, lon = map(math.radians, a)
    x, y = map(math.radians, b)
    h = math.sin((lat-x)/2)**2 + math.cos(lat)*math.cos(x)*math.sin((lon-y)/2)**2
    return 12742017.6 * math.asin(math.sqrt(min(1., h)))


def _endpoint(conn, point, limit):
    """Resolve the sole eligible endpoint independently, including ID ties."""
    lat, lon = coords(point)
    delta = (limit+1)/100000
    rows = conn.execute("SELECT id,lat,lon FROM nodes WHERE snap=1 AND lat BETWEEN ? AND ? "
                        "AND lon BETWEEN ? AND ?", (lat-delta, lat+delta, lon-delta, lon+delta))
    best = min(((_metres((lat, lon), (x, y)), ident, x, y) for ident, x, y in rows), default=None)
    assert best and best[0] <= limit, "no eligible endpoint within walking tolerance"
    return best


def graph_path_proof(conn, path, start, end, limits=(30, 30)):
    """Require directed continuity between both canonical endpoint identities."""
    a, b = (_endpoint(conn, point, limit) for point, limit in zip((start, end), limits))
    assert len(path) >= 2 and coords(path[0]) == a[2:] and coords(path[-1]) == b[2:]
    frontier = {a[1]}
    for previous, point in zip(path, path[1:]):
        expected = _metres(coords(previous), coords(point))
        reached = set()
        for src in frontier:
            for dst, length in conn.execute(
                    "SELECT e.dst,e.length_m FROM edges e JOIN nodes n ON n.id=e.dst "
                    "WHERE e.src=? AND n.lat=? AND n.lon=?", (src, *coords(point))):
                if 0 < length and abs(length-expected) <= .02:
                    reached.add(dst)
        assert reached, "walking geometry contains an unconnected or wrong-direction segment"
        frontier = reached
    assert b[1] in frontier, "walking path did not end at the nearest eligible node"


def coords(p):return (p['lat'],p['lon'])

def check_shape(leg,index,shapes):
    geo=leg.get('geometry') or {}
    expected=index.execute('SELECT st.sequence,st.stop_id,s.name,s.lat,s.lon FROM stop_times st JOIN stops s USING(stop_id) WHERE trip_id=? AND sequence BETWEEN ? AND ? ORDER BY sequence',(leg['trip_id'],leg['from_sequence'],leg['to_sequence'])).fetchall()
    assert expected==[(p['sequence'],p['stop_id'],p['name'],p['lat'],p['lon']) for p in geo['points']]
    if geo.get('type')!='gtfs_shape':
        assert 'path' not in geo
        return {'type':'indexed_stops_only','points':len(expected)}
    ev=geo['evidence']
    index_sha=index.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
    assert ev['sha256']==index_sha and ev['alignment_scope']=='complete_ordered_trip'
    sidecar_sha=shapes.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
    assert sidecar_sha==index_sha
    shid,raw=shapes.execute('SELECT shape_id,vertices FROM trip_shapes JOIN shapes USING(shape_id) WHERE trip_id=?',(leg['trip_id'],)).fetchone()
    assert ev['shape_id']==shid and ev['max_stop_alignment_m']<=100.0
    published=list(struct.iter_unpack('<dd',raw))
    dedup=[p for i,p in enumerate(published) if i==0 or p!=published[i-1]]
    rendered=[coords(p) for p in geo['path']]
    inner=rendered[1:-1]
    # All interior rendered vertices must be a contiguous ordered subsequence
    # of the actual published shape; only first/last clipping points may be
    # linearly interpolated from these source segments.
    positions=[i for i in range(len(dedup)-len(inner)+1) if dedup[i:i+len(inner)]==inner]
    assert positions,(leg['route_id'],'non-source interior vertices')
    def on_segment(p,a,b):
        x,y=p;ax,ay=a;bx,by=b;dx=bx-ax;dy=by-ay;z=dx*dx+dy*dy
        if not z:return abs(x-ax)<1e-9 and abs(y-ay)<1e-9
        t=((x-ax)*dx+(y-ay)*dy)/z
        return -1e-8<=t<=1+1e-8 and abs(x-(ax+t*dx))<1e-9 and abs(y-(ay+t*dy))<1e-9
    if inner:
        assert any(on_segment(rendered[0],dedup[max(0,i-1)],dedup[i]) and on_segment(rendered[-1],dedup[i+len(inner)-1],dedup[min(len(dedup)-1,i+len(inner))]) for i in positions),(leg['route_id'],'invalid clipping endpoints')
    else:
        assert any(on_segment(rendered[0],a,b) and on_segment(rendered[1],a,b) for a,b in zip(dedup,dedup[1:]))
    return {'type':'published_shape','points':len(expected),'vertices':len(rendered),'max_alignment_m':ev['max_stop_alignment_m']}
