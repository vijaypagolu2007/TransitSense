"""Independent walking-network and multimodal evidence QA.

Only fictional coordinates/schedules are synthesized in these unit fixtures.
Real-data verification uses the operator/community sources separately.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import csv
import io
import math
import unittest

from transitsense import gtfs

IST=timezone(timedelta(hours=5, minutes=30))
NOW=datetime(2026,12,25,8,0,tzinfo=IST)
LAT,LON=17.4,78.5

# At this latitude, .001 degrees is approximately 110 m latitude or 106 m longitude.
def point(x,y):
    return {'lat':LAT+y*.001,'lon':LON+x*.001}

def node(n,x,y,tags=None):
    p=point(x,y);return n,p['lat'],p['lon'],tags or {}

def way(ids,tags=None):
    return ids,tags or {'highway':'footway'}

def coords(p):
    return round(p['lat'],7),round(p['lon'],7)

def csv_text(rows):
    out=io.StringIO()
    csv.writer(out,lineterminator='\n').writerows(rows)
    return out.getvalue()

def create_walk_graph(root,nodes,ways):
    from transitsense.walking import _build_graph_from_records, WalkingGraph
    root.mkdir(parents=True,exist_ok=True)
    # The fixture builder uses expected metadata to exercise the same runtime
    # validator; these coordinates are explicitly fictional, not source data.
    _build_graph_from_records(nodes,ways,root/'walk.sqlite3')
    return WalkingGraph(graph_dir=root)

class WalkingConnectivityQATests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)

    def test_path_follows_shared_nodes_not_a_straight_line(self):
        nodes=[node(1,0,0),node(2,0,1),node(3,1,1),node(4,1,0)]
        graph=create_walk_graph(self.root,nodes,[way([1,2,3]),way([3,4])])
        result=graph.route(point(0,0),point(1,0))
        self.assertIsNotNone(result)
        self.assertEqual(result['type'],'osm_pedestrian_path')
        self.assertEqual([coords(p) for p in result['path']], [coords(point(0,0)),coords(point(0,1)),coords(point(1,1)),coords(point(1,0))])
        self.assertGreater(result['distance_m'],300)
        self.assertGreater(result['estimated_seconds'],0)
        self.assertEqual(result['origin_snap_m'],0)
        self.assertEqual(result['destination_snap_m'],0)
        from transitsense.walking import SOURCE_SHA256
        self.assertEqual(result['evidence']['sha256'],SOURCE_SHA256)

    def test_crossing_geometry_does_not_create_a_shared_node(self):
        # X and Y cross at the same geographic coordinate, but deliberately
        # different OSM node IDs. No inferred intersection/transfer is allowed.
        nodes=[node(1,-1,0),node(2,0,0),node(3,1,0),
               node(4,0,-1),node(5,0,0),node(6,0,1)]
        graph=create_walk_graph(self.root,nodes,[way([1,2,3]),way([4,5,6])])
        self.assertIsNotNone(graph.route(point(-1,0),point(1,0)))
        self.assertIsNone(graph.route(point(-1,0),point(0,1)))

    def test_private_foot_no_and_barrier_access_are_not_assumed(self):
        for tags in ({'highway':'footway','access':'private'},
                     {'highway':'footway','foot':'no'},
                     {'highway':'motorway'}):
            with self.subTest(tags=tags):
                folder=self.root/str(len(list(self.root.iterdir())))
                nodes=[node(1,0,0),node(2,0,1),node(3,0,2),node(4,0,3)]
                graph=create_walk_graph(folder,nodes,[way([1,2]),way([2,3],tags),way([3,4])])
                self.assertIsNone(graph.route(point(0,0),point(0,3)))
        graph=create_walk_graph(self.root/'barrier',[node(1,0,0),node(2,0,1),node(3,0,2,{'barrier':'wall'}),node(4,0,3),node(5,0,4)],
                                [way([1,2,3,4,5])])
        self.assertIsNone(graph.route(point(0,0),point(0,4)))

    def test_snap_and_budget_limits_no_fabricated_connectors(self):
        graph=create_walk_graph(self.root,[node(1,0,0),node(2,1,0),node(3,2,0)],[way([1,2,3])])
        self.assertIsNone(graph.route(point(0,-2),point(2,0)))
        self.assertIsNone(graph.route(point(0,0),point(2,0),max_distance_m=100))
        result=graph.route(point(0,-.1),point(2,.1),max_distance_m=1000)
        self.assertIsNotNone(result)
        self.assertGreater(result['origin_snap_m'],0);self.assertGreater(result['destination_snap_m'],0)
        self.assertEqual(coords(result['path'][0]),coords(point(0,0)))
        self.assertEqual(coords(result['path'][-1]),coords(point(2,0)))
        self.assertNotIn(coords(point(0,-.1)),[coords(p) for p in result['path']])

    def test_directional_foot_restriction_and_bridge_snap(self):
        graph=create_walk_graph(self.root/'direction',[node(1,0,0),node(2,0,1),node(3,0,2)],
                                [way([1,2,3],{'highway':'footway','oneway:foot':'yes'})])
        self.assertIsNotNone(graph.route(point(0,0),point(0,2)))
        self.assertIsNone(graph.route(point(0,2),point(0,0)))
        bridge=create_walk_graph(self.root/'bridge',[node(1,0,0),node(2,0,1),node(3,0,2),node(4,0,3),node(5,0,4)],
            [way([1,2]),way([2,3,4],{'highway':'footway','bridge':'yes','layer':'1'}),way([4,5])])
        self.assertIsNotNone(bridge.route(point(0,0),point(0,4)))
        self.assertIsNone(bridge.route(point(0,2),point(0,4)), 'midbridge must not snap from ground-level location')

    def test_invalid_graph_provenance_disables_walking(self):
        from transitsense.walking import WalkingGraph
        import sqlite3
        create_walk_graph(self.root,[node(1,0,0),node(2,0,1)],[way([1,2])])
        with closing(sqlite3.connect(self.root/'walk.sqlite3')) as conn,conn:
            conn.execute('UPDATE metadata SET value=? WHERE key=?',('wrong-source-hash','sha256'))
        graph=WalkingGraph(self.root)
        self.assertFalse(graph.available)
        self.assertIsNone(graph.route(point(0,0),point(0,1)))


def transit_fixture_archive(root,mode,stops,trips,times):
    """Small fictional exact GTFS feed with a complete service calendar."""
    files={
        'agency.txt':'agency_name,agency_timezone\nFixture,Asia/Kolkata\n',
        'stops.txt':csv_text([['stop_id','stop_name','stop_lat','stop_lon','parent_station','location_type']]
            +[[sid,sid,p['lat'],p['lon'],'',0] for sid,p in stops]),
        'routes.txt':csv_text([['route_id','route_short_name','route_long_name'],[mode+'-route',mode,mode+' fixture route']]),
        'trips.txt':csv_text([['trip_id','route_id','service_id','trip_headsign','direction_id']]
            +[[tid,mode+'-route','weekday',headsign,direction] for tid,headsign,direction in trips]),
        'stop_times.txt':csv_text([['trip_id','stop_id','stop_sequence','arrival_time','departure_time','timepoint','pickup_type','drop_off_type']]
            +[[tid,sid,seq,stamp,stamp,1,0,0] for tid,sid,seq,stamp in times]),
        'calendar.txt':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nweekday,1,1,1,1,1,1,1,20261225,20261225\n',
        'feed_info.txt':'feed_version\n'+mode+'-fixture\n'
    }
    path=root/(mode+'.zip')
    with ZipFile(path,'w') as z:
        for name,contents in files.items():z.writestr(name,contents)
    return path


class MixedTemporalQATests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.origin=point(0,0);self.destination=point(42,0)
        # >1 km between transit termini: no accidental walk-only alternative
        # or same-mode direct route to destination. Access/egress use separate
        # connected segments; transfer path is a short L-shaped shared-node way.
        self.nodes=[node(1,0,0),node(2,1,0),node(3,20,0),node(4,20,1),node(5,21,1),
                    node(6,21,0),node(7,41,0),node(8,42,0)]
        self.graph=create_walk_graph(self.root/'walk',self.nodes,[way([1,2]),way([3,4,5,6]),way([7,8])])
        self.transfers=[{'bus_stop_id':'B1','metro_stop_id':'M0','facility':'Fixture interchange','source':'https://example.invalid/facility'}]
        bus=transit_fixture_archive(self.root,'bus',[('B0',point(1,0)),('B1',point(20,0))],
             [('BT','B1',0),('BR','B0',1)],
             [('BT','B0',1,'08:05:00'),('BT','B1',2,'08:15:00'),('BR','B1',1,'10:00:00'),('BR','B0',2,'10:10:00')])
        # Early metro departure leaves too soon even if traveler ignores the
        # generic interchange buffer. Late departure allows 8m station access.
        metro=transit_fixture_archive(self.root,'metro',[('M0',point(21,0)),('M1',point(41,0))],
             [('MT-early','M1',0),('MT-late','M1',0),('MR','M0',1)],
             [('MT-early','M0',1,'08:18:00'),('MT-early','M1',2,'08:32:00'),
              ('MT-late','M0',1,'08:37:00'),('MT-late','M1',2,'08:50:00'),
              ('MR','M1',1,'09:20:00'),('MR','M0',2,'09:35:00')])
        gtfs.build_index('bus',self.root/'bus.sqlite3',bus)
        gtfs.build_index('metro',self.root/'metro.sqlite3',metro)
        self.bus=gtfs.open_index(self.root/'bus.sqlite3');self.addCleanup(self.bus.close)
        self.metro=gtfs.open_index(self.root/'metro.sqlite3');self.addCleanup(self.metro.close)

    def plan(self,**kw):
        from transitsense.multimodal import plan_multimodal
        args={'origin':self.origin,'destination':self.destination,'depart':NOW,
              'transfers':self.transfers,'limit':3}
        args.update(kw)
        return plan_multimodal(self.bus,self.metro,args.pop('graph',self.graph),**args)

    def test_temporal_chain_uses_exact_ids_and_all_three_walks(self):
        result=self.plan(arrive_by=NOW+timedelta(hours=1,minutes=15))
        self.assertEqual(result['status'],'ok',result)
        j=next((j for j in result['journeys'] if len(j['legs'])==2),None)
        self.assertIsNotNone(j,result)
        self.assertEqual([(l['mode'],l['trip_id'],l['from_stop_id'],l['to_stop_id']) for l in j['legs']],
                         [('bus','BT','B0','B1'),('metro','MT-late','M0','M1')])
        self.assertEqual([w['kind'] for w in j['walks']],['access','transfer','egress'])
        self.assertEqual(j['scheduled_deadline_status'],'schedule_suggests_within_deadline')
        self.assertEqual(j['live_status'],'not_evaluated')
        self.assertEqual(j['transfer']['source'],'https://example.invalid/facility')
        instant=datetime.fromisoformat
        a,t,e=j['walks']; l0,l1=j['legs']
        self.assertLessEqual(instant(a['arrival']),instant(l0['departure']))
        self.assertEqual(instant(t['departure']),instant(l0['arrival']))
        # Cross-mode transfer includes real walking + explicit 8 minute metro
        # platform access + >=5 minute assumed interchange buffer.
        self.assertEqual(t['station_access_allowance_seconds'],480)
        self.assertGreaterEqual((instant(l1['departure'])-instant(l0['arrival'])).total_seconds(),
                                t['estimated_seconds']+480+300)
        self.assertEqual(e['station_access_allowance_seconds'],480)
        self.assertGreaterEqual(instant(j['arrival']),instant(l1['arrival'])+timedelta(seconds=e['estimated_seconds']+480))
        self.assertEqual(coords(t['path'][0]),coords(point(20,0)))
        self.assertEqual(coords(t['path'][-1]),coords(point(21,0)))
        self.assertIn(coords(point(20,1)),[coords(p) for p in t['path']])
        self.assertIn(coords(point(21,1)),[coords(p) for p in t['path']])

    def test_no_curated_link_no_mixed_itinerary_even_with_path(self):
        result=self.plan(transfers=[])
        self.assertFalse(any(len(j['legs'])>1 for j in result.get('journeys',[])),result)
        result=self.plan(transfers=[{**self.transfers[0],'bus_stop_id':'nonexistent'}])
        self.assertFalse(any(len(j['legs'])>1 for j in result.get('journeys',[])),result)

    def test_disconnected_transfer_graph_never_becomes_straight_line(self):
        # Same exact stops and apparent proximity, but no shared graph link.
        graph=create_walk_graph(self.root/'disconnected',self.nodes,[way([1,2]),way([3,4]),way([5,6]),way([7,8])])
        result=self.plan(graph=graph)
        self.assertFalse(any(len(j['legs'])>1 for j in result.get('journeys',[])),result)

    def test_deadline_includes_metro_station_exit_allowance(self):
        result=self.plan(arrive_by=NOW+timedelta(minutes=52))
        j=next((j for j in result.get('journeys',[]) if len(j['legs'])==2),None)
        self.assertIsNotNone(j,result)
        self.assertEqual(j['scheduled_deadline_status'],'schedule_suggests_after_deadline')

    def test_graph_missing_no_inferred_journey(self):
        result=self.plan(graph=None)
        self.assertEqual(result['status'],'unsupported',result)
        self.assertEqual(result['journeys'],[])

    def test_loopback_multimodal_auth_and_missing_graph_never_fetch(self):
        from transitsense.console import ConsoleService
        from transitsense.webserver import make_server
        from test_webserver import MetaParser
        import http.client, json, threading
        from unittest.mock import patch
        mem=self.root/'memory.sqlite3'
        def fail(*args,**kwargs):raise AssertionError('Unrequested provider/model call')
        svc=ConsoleService(self.root,mem,clock=lambda:NOW,walk_dir=self.root/'walk',
                           shape_dir=self.root/'missing-shapes',model_factory=fail,live_factory=fail)
        payload={'origin':self.origin,'destination':self.destination,'depart_at':NOW.isoformat(),'arrive_by':'09:15'}
        with make_server(self.root,mem,port=0,service=svc) as server:
            t=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.01},daemon=True);t.start()
            try:
                port=server.server_port;origin=f'http://127.0.0.1:{port}'
                def req(method,path,headers=None,body=None):
                    with closing(http.client.HTTPConnection('127.0.0.1',port,timeout=10)) as conn:
                        conn.request(method,path,body=body,headers=headers or {})
                        with closing(conn.getresponse()) as response:
                            return response.status,response.read(),dict(response.getheaders())
                status,html,_=req('GET','/')
                self.assertEqual(status,200);parser=MetaParser();parser.feed(html.decode())
                auth={'Origin':origin,'X-TransitSense-Token':parser.token,'Content-Type':'application/json'}
                with patch.object(svc,'dispatch',wraps=svc.dispatch) as dispatched, patch('transitsense.console.get_json',side_effect=fail) as fetched, patch('transitsense.multimodal._load_interchanges', return_value=self.transfers):
                    for headers in ({'Origin':origin,'Content-Type':'application/json'},
                                    {**auth,'Origin':'https://outside.invalid'},
                                    {**auth,'X-TransitSense-Token':'invalid'}):
                        status,_,_=req('POST','/api/multimodal',headers,json.dumps(payload))
                        self.assertIn(status,(401,403))
                    dispatched.assert_not_called()
                    for invalid in ({**payload,'origin':{'lat':True,'lon':78.5}},
                                    {**payload,'origin':{'lat':17.4,'lon':78.5,'send':'outside'}},
                                    {**payload,'live':'yes'},
                                    {**payload,'max_transfers':3}):
                        status,body,headers=req('POST','/api/multimodal',auth,json.dumps(invalid))
                        self.assertEqual(status,200)
                        self.assertEqual(json.loads(body)['status'],'invalid_request')
                        self.assertNotIn('Access-Control-Allow-Origin',headers)
                    status,body,_=req('POST','/api/multimodal',auth,json.dumps(payload))
                    self.assertEqual(status,200)
                    result=json.loads(body)
                    self.assertEqual(result['status'],'ok',result)
                    self.assertEqual(result['live_evidence']['status'],'not_evaluated')
                    self.assertFalse(result['saved_profile'])
                    # No graph + explicit live request must fail closed before
                    # provider use, rather than fabricate a walking connection.
                    svc.walk_dir=self.root/'missing-graph'
                    status,body,_=req('POST','/api/multimodal',auth,json.dumps({**payload,'live':True}))
                    self.assertEqual(status,200)
                    result=json.loads(body)
                    self.assertEqual(result['status'],'unavailable')
                    self.assertIn('walking',result['error'].casefold())
                    fetched.assert_not_called()
                    self.assertFalse(mem.exists())
            finally:
                server.shutdown();t.join(5)

    def test_reverse_metro_to_bus_sequence_has_station_allowance_on_correct_walks(self):
        result=self.plan(origin=self.destination,destination=self.origin,depart=NOW+timedelta(hours=1),
                         arrive_by=NOW+timedelta(hours=2,minutes=30))
        self.assertEqual(result['status'],'ok',result)
        j=next((j for j in result['journeys'] if len(j['legs'])==2),None)
        self.assertIsNotNone(j,result)
        self.assertEqual([(l['mode'],l['trip_id'],l['from_stop_id'],l['to_stop_id']) for l in j['legs']],
                         [('metro','MR','M1','M0'),('bus','BR','B1','B0')])
        a,t,e=j['walks']
        self.assertEqual(a['station_access_allowance_seconds'],480)
        self.assertEqual(t['station_access_allowance_seconds'],480)
        self.assertEqual(e['station_access_allowance_seconds'],0)
        self.assertEqual(coords(t['path'][0]),coords(point(21,0)))
        self.assertEqual(coords(t['path'][-1]),coords(point(20,0)))
        self.assertEqual(j['scheduled_deadline_status'],'schedule_suggests_within_deadline')
