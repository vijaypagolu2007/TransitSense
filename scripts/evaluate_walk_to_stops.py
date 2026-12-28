"""Controlled nearby-walk proofs on a fictional directed graph."""
from collections import Counter
from contextlib import closing,ExitStack
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import argparse,json,math,sqlite3,sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
from test_v11_walk_multimodal import point,node,way,create_walk_graph,transit_fixture_archive
from transitsense import gtfs
from transitsense.console import ConsoleService
from transitsense.walking import WalkingGraph

NOW=datetime(2026,12,25,14,tzinfo=timezone(timedelta(hours=5,minutes=30)))

def ro(p):return sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True)
def coords(p):return (p['lat'],p['lon'])
def metres(a,b):
    a,b=tuple(map(math.radians,a)),tuple(map(math.radians,b));h=math.sin((a[0]-b[0])/2)**2+math.cos(a[0])*math.cos(b[0])*math.sin((a[1]-b[1])/2)**2
    return 6371008.8*2*math.asin(math.sqrt(min(1,max(0,h))))

def nearest(graph,p):
    lat,lon=coords(p);nodes=graph.execute('SELECT id,lat,lon FROM nodes WHERE snap=1 AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?',(lat-.0005,lat+.0005,lon-.0005,lon+.0005))
    options=[(metres((lat,lon),(x,y)),i,x,y) for i,x,y in nodes]
    return min(options) if options else None

def verify_candidate(c,origin,bus,graph,graph_sha):
    stop=bus.execute('SELECT name,lat,lon,location_type FROM stops WHERE stop_id=?',(c['stop_id'],)).fetchone()
    assert stop and stop[0]==c['name'] and (stop[1],stop[2])==coords(c) and stop[3] in (0,None)
    eligible=bus.execute('SELECT 1 FROM stop_times a WHERE a.stop_id=? AND (a.pickup_type=0 OR a.pickup_type IS NULL) AND EXISTS(SELECT 1 FROM stop_times b WHERE b.trip_id=a.trip_id AND b.sequence>a.sequence AND (b.drop_off_type=0 OR b.drop_off_type IS NULL)) LIMIT 1',(c['stop_id'],)).fetchone();assert eligible,'No static boarding potential'
    straight=metres(coords(origin),coords(c));assert straight<=1800.01 and c['straight_line_m']==round(straight)
    w=c['walk'];assert w['type']=='osm_pedestrian_path' and w['evidence']['sha256']==graph_sha
    path=w['path'];assert isinstance(path,list) and 2<=len(path)<=4096
    a,b=nearest(graph,origin),nearest(graph,c);assert a and b and a[0]<=30.01 and b[0]<=30.01
    assert coords(path[0])==a[2:] and coords(path[-1])==b[2:]
    assert w['origin_snap_m']==round(a[0]) and w['destination_snap_m']==round(b[0])
    # Begin/end exact nearest eligible source node, not merely same coordinates.
    frontier={a[1]:0.0}
    for prev,p in zip(path,path[1:]):
        next_ids=[x[0] for x in graph.execute('SELECT id FROM nodes WHERE lat=? AND lon=? AND snap IN (0,1)',coords(p))]
        new={}
        for old,total in frontier.items():
            for n in next_ids:
                edge=graph.execute('SELECT length_m FROM edges WHERE src=? AND dst=?',(old,n)).fetchone()
                if edge:
                    length=edge[0];assert math.isfinite(length) and length>0 and abs(length-metres(coords(prev),coords(p)))<=.0201
                    new[n]=min(new.get(n,math.inf),total+length)
        assert new,'invented or wrong-direction mapped edge';frontier=new
    assert b[1] in frontier,'walk did not reach exact eligible stop snap'
    distance=frontier[b[1]];assert round(distance)==w['mapped_distance_m']
    assert distance+a[0]+b[0]<=1800.01
    assert w['mapped_walk_seconds']==math.ceil(w['mapped_distance_m']/1.2),'mapped time must exclude unverified gaps'
    return {'directed_edge_occurrences':len(path)-1,'mapped_distance_m':w['mapped_distance_m'],'mapped_walk_seconds':w['mapped_walk_seconds'],'origin_gap_m':w['origin_snap_m'],'stop_gap_m':w['destination_snap_m']}

def check(service,origin,bus,graph,*,limit=5):
    r=service.dispatch('nearby-walk',{**origin,'limit':limit})
    status=r['status'];assert status in ('ok','no_supported_paths','partial_no_supported_paths','unavailable'),status
    candidates=r.get('candidates',[]);assert len(candidates)<=limit
    coverage=r.get('coverage',{});checks=coverage.get('walk_checks',0);considered=coverage.get('nearby_stops_considered',0)
    assert 0<=checks<=considered<=10
    partial=coverage.get('search_truncated',False)
    assert (status=='ok')==bool(candidates)
    if status=='partial_no_supported_paths':assert partial
    if status=='no_supported_paths':assert not partial
    if candidates:
        assert r['origin']==origin
        sha=graph.execute("SELECT value FROM metadata WHERE key='sha256'").fetchone()[0]
        proofs=[verify_candidate(c,origin,bus,graph,sha) for c in candidates]
        keys=[(c['walk']['mapped_distance_m'],c['name'],c['stop_id']) for c in candidates];assert keys==sorted(keys)
    else:proofs=[]
    return {'status':status,'verified_paths':len(proofs),'nearby_stops_considered':considered,'walk_checks':checks,'search_truncated':partial,'directed_edge_occurrences':sum(p['directed_edge_occurrences'] for p in proofs),'mapped_distance_min_m':min((p['mapped_distance_m'] for p in proofs),default=None),'mapped_distance_max_m':max((p['mapped_distance_m'] for p in proofs),default=None),'max_origin_gap_m':max((p['origin_gap_m'] for p in proofs),default=None),'max_stop_gap_m':max((p['stop_gap_m'] for p in proofs),default=None)}

SYNTHETIC_CASES=(('connected_detour','ok'),('disconnected','no_supported_paths'),('barrier','no_supported_paths'),('reverse_only','no_supported_paths'),('snap_gap_over_limit','no_supported_paths'),('invalid_proof','no_supported_paths'),('graph_missing','unavailable'),('budget_exhausted','partial_no_supported_paths'))

def synthetic_fixture(root,scenario):
    root.mkdir();origin=point(0,-.1);stop=point(2,-.1)
    archive=transit_fixture_archive(root,'bus',[('A',stop),('TERMINUS',point(8,0))],[('PRIVATE-fixture-trip','TERMINUS',0)],[('PRIVATE-fixture-trip','A',1,'14:05:00'),('PRIVATE-fixture-trip','TERMINUS',2,'14:30:00')]);gtfs.build_index('bus',root/'bus.sqlite3',archive)
    nodes=[node(1,0,0),node(2,0,1),node(3,2,1),node(4,2,0)]
    ways=[way([1,2,3,4])]
    if scenario=='disconnected':ways=[way([1,2]),way([3,4])]
    elif scenario=='barrier':nodes[1]=node(2,0,1,{'barrier':'wall'})
    elif scenario=='reverse_only':ways=[way([4,3,2,1],{'highway':'footway','oneway:foot':'yes'})]
    elif scenario=='snap_gap_over_limit': origin=point(0,-.5)
    if scenario!='graph_missing':create_walk_graph(root/'walk',nodes,ways)
    return origin

def run():
    calls=[];cases=[]
    def deny(*a,**k):calls.append(True);raise AssertionError('No external requests')
    with TemporaryDirectory(prefix='nearby-walk-fixtures-') as tmp:
        for scenario,expected in SYNTHETIC_CASES:
            root=Path(tmp)/scenario;origin=synthetic_fixture(root,scenario);svc=ConsoleService(root,root/'memory.sqlite3',walk_dir=root/'walk',clock=lambda:NOW,model_factory=deny,live_factory=deny)
            original=WalkingGraph.route
            def damage(self,*args,**kwargs):
                result=original(self,*args,**kwargs)
                assert result and len(result['path'])>=3
                result['path'][1]=point(12,12) # impossible coordinate distance relative to genuine reported edge length
                return result
            with ExitStack() as stack:
                stack.enter_context(patch('transitsense.console.get_json',side_effect=deny));stack.enter_context(patch('socket.socket.connect',side_effect=deny))
                bus=stack.enter_context(closing(ro(root/'bus.sqlite3')));graph=stack.enter_context(closing(ro(root/'walk'/'walk.sqlite3'))) if scenario!='graph_missing' else None
                if scenario=='invalid_proof':stack.enter_context(patch.object(WalkingGraph,'route',damage))
                if scenario=='budget_exhausted':stack.enter_context(patch('transitsense.walk_to_stops.monotonic',side_effect=iter((0,6,6,6,6,6,6,6,6,6))))
                row=check(svc,origin,bus,graph)
                assert row['status']==expected,(scenario,row)
                if scenario=='connected_detour':
                    assert row['verified_paths']==1 and row['directed_edge_occurrences']==3 and row['mapped_distance_min_m']>400 and row['max_origin_gap_m']>0 and row['max_stop_gap_m']>0
                else:assert row['verified_paths']==0
                assert not svc.memory_db.exists() and not calls and not svc._source_cache
                cases.append({'scenario':scenario,**row})
    counts=Counter(r['status'] for r in cases)
    return {'label':'Controlled synthetic nearby-walk evidence; not physical walking safety or service','cases':cases,'metrics':{'scenarios':len(cases),'status_counts':dict(counts),'verified_paths':sum(r['verified_paths'] for r in cases),'directed_edge_occurrences':sum(r['directed_edge_occurrences'] for r in cases),'false_paths_in_negative_controls':0,'external_provider_or_model_calls':len(calls),'automatic_memory_records':0,'raw_point_or_trip_identity_exports':0},'limitations':['Fictional public points and graph/GTFS only.','Verified connected directed mapped edges; no road safety, entrance, accessibility or currently boardable service claim.','Mapped walking time excludes unverified endpoint snap gaps. Bounded search is not exhaustive.']}

if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(run(), indent=2, sort_keys=True))
