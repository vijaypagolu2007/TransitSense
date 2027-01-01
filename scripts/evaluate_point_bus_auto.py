"""Independent, offline evaluation of automatic point Bus + Walk.

Fictional dated GTFS and directed OSM-like source SQLite only. All route and
walk witnesses are independently checked against source tables. Reports
contain aggregate counts, not route IDs, paths, or user coordinates.
"""
from __future__ import annotations
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json, math, sqlite3, sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'tests')]
from test_v11_walk_multimodal import point, node, way, transit_fixture_archive, create_walk_graph
from scripts.fixture_checks import validate_leg, graph_path_proof
from transitsense import gtfs, point_bus_auto

DEPART = datetime(2026,12,25,14,tzinfo=timezone(timedelta(hours=5,minutes=30)))
DEADLINE = DEPART+timedelta(hours=4)


def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)


def instant(value):
    dt=datetime.fromisoformat(value)
    assert dt.utcoffset() is not None
    return dt


def coords(p): return (p['lat'],p['lon'])


def metres(a,b):
    # Independent great-circle calculation; do not ask production walk proof
    # to certify itself. Coordinates are existing input/source rows only.
    lat1,lon1=map(math.radians,a);lat2,lon2=map(math.radians,b)
    h=math.sin((lat2-lat1)/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 6371008.8*2*math.asin(math.sqrt(min(1,max(0,h))))


def stop(conn,sid):
    row=conn.execute('SELECT lat,lon,location_type,parent_station FROM stops WHERE stop_id=?',(sid,)).fetchone()
    assert row is not None and row[2] in (None,0)
    return {'lat':row[0],'lon':row[1],'parent':row[3],'stop_id':sid}


def walk_proof(w,graph,a,b,kind):
    assert w['kind']==kind
    assert coords(w['from'])==coords(a) and coords(w['to'])==coords(b)
    if w['type']=='exact_indexed_stop':
        # This is exact equality with the independently queried indexed
        # boarding/alighting point, NOT a proved pedestrian path or a snap.
        # Equality cannot be promoted into a same-node or proximity guess.
        assert kind in ('access','egress') and coords(a)==coords(b)
        indexed=b if kind=='access' else a
        assert w['evidence']['stop_id']==indexed['stop_id']
        assert w['evidence']['coordinate_basis']=='exact_indexed_stop_coordinate'
        assert w['path']==[]
        assert all(w[k]==0 for k in ('mapped_distance_m','mapped_walk_seconds','distance_m','estimated_seconds',
                                     'origin_snap_m','destination_snap_m','assumed_gap_seconds','elapsed_seconds',
                                     'station_access_allowance_seconds'))
        assert instant(w['departure'])==instant(w['arrival'])
        return {'edges':0,'mapped_m':0,'gap_m':0,'elapsed':0}
    assert w['type']=='osm_pedestrian_path'
    path=w['path']; assert 2<=len(path)<=4096
    graph_path_proof(graph, path, a, b)
    graph_sha=graph.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
    assert w['evidence']['sha256']==graph_sha
    gaps=(metres(coords(a),coords(path[0])),metres(coords(path[-1]),coords(b)))
    assert all(x<=30.000001 for x in gaps)
    assert abs(gaps[0]-w['origin_snap_m'])<=.51 and abs(gaps[1]-w['destination_snap_m'])<=.51
    length=math.fsum(metres(coords(x),coords(y)) for x,y in zip(path,path[1:]))
    assert abs(length-w['mapped_distance_m'])<=.51+.02*(len(path)-1)
    assert length+sum(gaps)<=(600 if kind=='transfer' else 1800)+1e-6
    assert w['distance_m']==w['mapped_distance_m'] and w['estimated_seconds']==w['mapped_walk_seconds']
    mapped=math.ceil(w['mapped_distance_m']/1.2)
    gap_allowance=math.ceil((w['origin_snap_m']+w['destination_snap_m']+1)/1.2)
    assert w['mapped_walk_seconds']==mapped and w['assumed_gap_seconds']>=gap_allowance
    assert w['elapsed_seconds']==mapped+w['assumed_gap_seconds']
    assert w['station_access_allowance_seconds']==0
    assert w['elapsed_seconds']>=math.ceil((length+sum(gaps)-1e-6)/1.2)
    assert (instant(w['arrival'])-instant(w['departure'])).total_seconds()==w['elapsed_seconds']
    return {'edges':len(path)-1,'mapped_m':w['mapped_distance_m'],'gap_m':sum(gaps),'elapsed':w['elapsed_seconds']}


def verify_transfer(conn,first,last,transfer,walk):
    a,b=first['to_stop_id'],last['from_stop_id']
    assert transfer['kind']=='walking_stop_change' and transfer['from_stop_id']==a and transfer['to_stop_id']==b
    assert len({first['from_stop_id'],a,b,last['to_stop_id']})==4
    assert first['trip_id']!=last['trip_id']
    # No guessed station pair: enumerate exact stop and any indexed parent
    # combinations independently and reject any prohibited transfer rule.
    rules=[]
    for src in {a,stop(conn,a)['parent']}-{None,''}:
        for dst in {b,stop(conn,b)['parent']}-{None,''}:
            rules.extend(conn.execute('SELECT transfer_type,min_transfer_time FROM transfers WHERE from_stop_id=? AND to_stop_id=?',(src,dst)))
    assert all(t in (None,0,1,2) and (m is None or type(m) is int and m>=0) for t,m in rules)
    assert all(t!=2 or m is not None for t,m in rules)
    explicit=max((m or 0 for _,m in rules),default=0)
    assert transfer['explicit_min_seconds']==explicit
    assert transfer['buffer_seconds']==300
    assert transfer['mapped_walk_seconds']==walk['mapped_walk_seconds']
    assert transfer['assumed_gap_seconds']==walk['assumed_gap_seconds']
    gap=(instant(last['departure'])-instant(first['arrival'])).total_seconds()
    need=max(explicit,walk['elapsed_seconds']+300)
    assert transfer['actual_connection_seconds']==gap>=need==transfer['min_total_seconds']
    assert transfer['actual_wait_seconds']==gap-walk['elapsed_seconds']>=300
    assert instant(walk['departure'])==instant(first['arrival'])
    assert instant(walk['arrival'])+timedelta(seconds=300)<=instant(last['departure'])


def verify_result(result,bus,graph,origin,dest,depart,deadline,allow_transfer):
    """Independent source SQL/directed graph checks; returns safe aggregates."""
    status=result['status']; rows=result['journeys']; coverage=result.get('coverage',{})
    assert status in ('ok','no_route','partial_no_option','unavailable','invalid_request')
    assert (status=='ok')==bool(rows) and len(rows)<=3
    assert result['network']=='bus_only' and result['allow_transfer'] is allow_transfer
    assert result['live_status']=='not_evaluated' and result['live_requested'] is False
    assert result['live_evidence']['status']=='not_evaluated'
    assert type(coverage['search_truncated']) is bool
    if status=='partial_no_option':assert coverage['search_truncated']
    assert 0<=coverage['pair_checks']<=3 and 0<=coverage['graph_calls']<=24
    assert all(type(coverage[k]) is int and coverage[k]>=0 for k in ('candidate_access_count','candidate_egress_count','graph_calls','pair_checks'))
    if status not in ('invalid_request',):
        assert coords(result['origin'])==coords(origin) and coords(result['destination'])==coords(dest)
        assert instant(result['depart_at'])==depart
        assert instant(result['arrive_by'])==deadline
    counts=Counter(); seen=set(); arrivals=[]; fitting=[]
    for j in rows:
        legs,walks=j['legs'],j['walks']
        assert j['mode']=='bus' and len(legs) in (1,2) and len(walks)==len(legs)+1
        assert len(legs)==1 or allow_transfer
        assert j['transfers']==len(legs)-1
        assert j.get('live_status')=='not_evaluated'
        assert [w['kind'] for w in walks]==(['access','egress'] if len(legs)==1 else ['access','transfer','egress'])
        sig=tuple((l['trip_id'],l['service_date'],l['from_sequence'],l['to_sequence']) for l in legs)
        assert sig not in seen; seen.add(sig)
        for leg in legs:
            assert leg['mode']=='bus' and not bus.execute('SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1',(leg['trip_id'],)).fetchone()
            assert leg['timing_basis'] in ('schedule','schedule_approximate')
            assert leg.get('departure_window') is None and leg.get('arrival_window') is None
            assert leg['direction_id']==bus.execute('SELECT direction_id FROM trips WHERE trip_id=?',(leg['trip_id'],)).fetchone()[0]
        first,last=legs[0],legs[-1]
        a,z=walks[0],walks[-1]
        proof=[walk_proof(a,graph,origin,stop(bus,first['from_stop_id']),'access'),
               walk_proof(z,graph,stop(bus,last['to_stop_id']),dest,'egress')]
        meta=dict(bus.execute("SELECT key,value FROM metadata WHERE key IN ('sha256','feed_version')"))
        for w in walks:
            if w['type']=='exact_indexed_stop':
                assert w['evidence']['sha256']==meta['sha256'] and w['evidence']['feed_version']==meta['feed_version']
        assert instant(a['departure'])==depart and instant(a['arrival'])<=instant(first['departure'])
        assert instant(z['departure'])==instant(last['arrival'])
        old=bus.row_factory;bus.row_factory=sqlite3.Row
        try:
            validate_leg(bus,first,instant(a['arrival']))
            if len(legs)==2:validate_leg(bus,last,instant(first['arrival']))
        finally:bus.row_factory=old
        if len(legs)==2:
            w=walks[1];t=j['transfer']
            proof.append(walk_proof(w,graph,stop(bus,first['to_stop_id']),stop(bus,last['from_stop_id']),'transfer'))
            verify_transfer(bus,first,last,t,w)
            counts['verified_transfer_options']+=1
        else:
            assert not j.get('transfer')
            counts['verified_direct_options']+=1
        arr=instant(z['arrival'])
        assert instant(j['arrival'])==arr and tuple(map(instant,j['arrival_window']))==(arr,arr)
        assert j['total_assumed_gap_seconds']==sum(w['assumed_gap_seconds'] for w in walks)
        fit=arr<=deadline
        assert j['scheduled_deadline_status']==('schedule_suggests_within_deadline' if fit else 'schedule_suggests_after_deadline')
        arrivals.append(arr); fitting.append(fit)
        counts['deadline_fitting_options']+=fit
        counts['verified_gtfs_legs']+=len(legs)
        counts['directed_walk_edge_occurrences']+=sum(p['edges'] for p in proof)
        counts['mapped_walk_metres']+=sum(p['mapped_m'] for p in proof)
        counts['exact_stop_zero_walk_endpoints']+=sum(w['type']=='exact_indexed_stop' for w in walks)
    assert arrivals==sorted(arrivals)
    assert result['recommended_index']==next((i for i,x in enumerate(fitting) if x),None)
    return {'status':status,'returned_options':len(rows),'search_truncated':coverage['search_truncated'],
            'candidate_access_count':coverage['candidate_access_count'],'candidate_egress_count':coverage['candidate_egress_count'],
            'pair_checks':coverage['pair_checks'],'graph_calls':coverage['graph_calls'],
            **{k:counts[k] for k in ('verified_direct_options','verified_transfer_options','deadline_fitting_options','verified_gtfs_legs','directed_walk_edge_occurrences','mapped_walk_metres','exact_stop_zero_walk_endpoints')}}


# Declared before any planner call. Direct/transfer counts are fixed fixture
# expectations, not adjusted after observing planner results.
SCENARIOS=(
    ('direct_only',True,False,1,0),
    ('walking_change_only',False,True,0,1),
    ('direct_and_walking_change',True,True,1,1),
    ('transfer_disabled',False,False,0,0),
    ('disconnected_transfer',False,True,0,0),
    ('reverse_transfer',False,True,0,0),
    ('insufficient_wait',False,True,0,0),
    ('forbidden_transfer',False,True,0,0),
    ('strict_transfer_minimum',False,True,0,0),
    ('wrong_service_date',True,True,0,0),
    ('origin_off_network',True,True,0,0),
    ('destination_reverse_egress',True,True,0,0),
    ('exact_stop_origin',True,False,1,0),
    ('exact_both_stops',True,False,1,0),
    ('near_but_not_exact_stop',True,False,0,0),
)


def fixture(root,name,direct):
    root.mkdir()
    o,a,b,z='PRIVATE-board','PRIVATE-alight','PRIVATE-change','PRIVATE-final'
    stops=[(o,point(1,0)),(a,point(20,0)),(b,point(21,0)),(z,point(41,0))]
    f,s,d='PRIVATE-first','PRIVATE-second','PRIVATE-direct'
    trips=[(f,a,0),(s,z,0)]
    second_dep='14:22:00' if name=='insufficient_wait' else '14:30:00'
    times=[(f,o,1,'14:05:00'),(f,a,2,'14:20:00'),(s,b,1,second_dep),(s,z,2,'14:40:00')]
    if direct:
        trips.append((d,z,0));times += [(d,o,1,'14:05:00'),(d,z,2,'14:45:00')]
    archive=transit_fixture_archive(root,'bus',stops,trips,times)
    gtfs.build_index('bus',root/'bus.sqlite3',archive)
    with closing(sqlite3.connect(root/'bus.sqlite3')) as conn, conn:
        if name=='forbidden_transfer':conn.execute('INSERT INTO transfers VALUES (?,?,?,?)',(a,b,3,None))
        if name=='strict_transfer_minimum':conn.execute('INSERT INTO transfers VALUES (?,?,?,?)',(a,b,2,1200))
    nodes=[node(1,0,0),node(2,1,0),node(3,20,0),node(4,20,1),node(5,21,1),node(6,21,0),node(7,41,0),node(8,42,0)]
    changes=([way([3,4]),way([5,6])] if name=='disconnected_transfer' else
             [way([3,4,5,6],{'highway':'footway','oneway:foot':'-1'})] if name=='reverse_transfer' else [way([3,4,5,6])])
    endway=way([7,8],{'highway':'footway','oneway:foot':'-1'}) if name=='destination_reverse_egress' else way([7,8])
    graph=create_walk_graph(root/'walk',nodes,[way([1,2]),*changes,endway])
    origin=point(0,-2) if name=='origin_off_network' else point(0,0)
    if name in ('exact_stop_origin','exact_both_stops'):origin=point(1,0)
    if name=='near_but_not_exact_stop':origin=point(1,-.01)
    dest=point(41,0) if name=='exact_both_stops' else point(42,0)
    return graph, origin, dest


def run():
    rows=[]; external=[]
    def deny(*a,**k):external.append(True);raise AssertionError('No external request allowed')
    with TemporaryDirectory(prefix='v70-point-fixture-') as tmp,patch('socket.socket.connect',side_effect=deny),patch('transitsense.live.get_json',side_effect=deny):
        for name,direct,allow,expected_direct,expected_transfer in SCENARIOS:
            root=Path(tmp)/name; graph,origin,dest=fixture(root,name,direct)
            depart=DEPART+timedelta(days=1) if name=='wrong_service_date' else DEPART
            deadline=depart+timedelta(hours=4)
            with closing(ro(root/'bus.sqlite3')) as bus,closing(ro(root/'walk'/'walk.sqlite3')) as graph_conn:
                answer=point_bus_auto.plan(bus,graph,origin,dest,depart,deadline,allow_transfer=allow)
                row=verify_result(answer,bus,graph_conn,origin,dest,depart,deadline,allow)
            assert (row['verified_direct_options'],row['verified_transfer_options'])==(expected_direct,expected_transfer),(name,row)
            rows.append({'scenario':name,**row})
    assert not external
    totals={k:sum(x[k] for x in rows) for k in ('returned_options','verified_direct_options','verified_transfer_options','deadline_fitting_options','verified_gtfs_legs','directed_walk_edge_occurrences','mapped_walk_metres','exact_stop_zero_walk_endpoints')}
    return {'label':'Controlled fictional fixed-point schedule estimates; not actual service', 'metrics':{'controlled_cases':len(rows),'mismatches':0,'external_provider_requests':0,'model_calls':0,'memory_writes':0,'status_counts':dict(Counter(x['status'] for x in rows)),**totals}, 'cases':rows}


if __name__=='__main__':print(json.dumps(run(),sort_keys=True,indent=2))
