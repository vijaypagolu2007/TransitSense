"""Independent v2.3 exact four-stop walking-change synthetic archive/graph."""
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import sqlite3,json,unittest
import test_v11_walk_multimodal as v11
from test_v12_point_qa import NOW,AT
from test_v15_access_qa import verify_path
from transitsense import gtfs,shape_geometry
from transitsense.console import ConsoleService

STOPS={'A':('Origin Terminal',v11.point(0,0)),'X':('Alight Stop',v11.point(20,.1)),'Y':('Board Stop',v11.point(21,.1)),'B':('Destination Terminal',v11.point(42,0))}
SHAPES={'first':[STOPS['A'][1],v11.point(10,1),STOPS['X'][1]],'second':[STOPS['Y'][1],v11.point(31,-1),STOPS['B'][1]]}

@contextmanager
def change_fixture(*,short_only=False,graph_available=True,directed=True,forbidden=False):
    with TemporaryDirectory() as d:
        root=Path(d)
        files={'agency.txt':'agency_name,agency_timezone\nFixture,Asia/Kolkata\n',
            'stops.txt':v11.csv_text([['stop_id','stop_name','stop_lat','stop_lon','parent_station','location_type']]+[[key,name,p['lat'],p['lon'],'',0] for key,(name,p) in STOPS.items()]),
            'routes.txt':'route_id,route_short_name,route_long_name\nr1,101,First published fixture bus\nr2,202,Second published fixture bus\n',
            'calendar.txt':'service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\nS,1,1,1,1,1,1,1,20261225,20261225\n',
            'feed_info.txt':'feed_version\nbus-fixture\n'}
        trips=[['r1','PRIVATE-FIRST','S','Alight Stop',0,'first'],['r2','PRIVATE-SHORT','S','Destination Terminal',0,'second']]
        times=[['PRIVATE-FIRST','A',1,'08:05:00','08:05:00',1,0,0],['PRIVATE-FIRST','X',2,'08:15:00','08:15:00',1,0,0],['PRIVATE-SHORT','Y',1,'08:19:00','08:19:00',1,0,0],['PRIVATE-SHORT','B',2,'08:40:00','08:40:00',1,0,0]]
        if not short_only:
            trips.append(['r2','PRIVATE-CONNECTION','S','Destination Terminal',0,'second'])
            times.extend([['PRIVATE-CONNECTION','Y',1,'08:30:00','08:30:00',1,0,0],['PRIVATE-CONNECTION','B',2,'08:55:00','08:55:00',1,0,0]])
        files['trips.txt']=v11.csv_text([['route_id','trip_id','service_id','trip_headsign','direction_id','shape_id']]+trips)
        files['stop_times.txt']=v11.csv_text([['trip_id','stop_id','stop_sequence','arrival_time','departure_time','timepoint','pickup_type','drop_off_type']]+times)
        files['shapes.txt']=v11.csv_text([['shape_id','shape_pt_lat','shape_pt_lon','shape_pt_sequence']]+[[name,p['lat'],p['lon'],i+1] for name,pts in SHAPES.items() for i,p in enumerate(pts)])
        if forbidden:files['transfers.txt']='from_stop_id,to_stop_id,transfer_type,min_transfer_time\nX,Y,3,\n'
        archive=root/'bus.zip'
        with ZipFile(archive,'w') as z:
            for n,b in files.items():z.writestr(n,b)
        gtfs.build_index('bus',root/'bus.sqlite3',archive)
        shape_geometry.build_shape_index('bus',root,root/'shapes',archive)
        if graph_available:
            v11.create_walk_graph(root/'walk',[v11.node(1,20,0),v11.node(2,20,1),v11.node(3,21,1),v11.node(4,21,0)],
             [v11.way([1,2,3,4] if directed else [4,3,2,1],{'highway':'footway','oneway:foot':'yes'})])
        calls=[]
        def deny(*a,**k):calls.append('forbidden');raise AssertionError('No provider/model authorized')
        svc=ConsoleService(root,root/'walk-change-memory.sqlite3',walk_dir=root/'walk',shape_dir=root/'shapes',clock=lambda:NOW,model_factory=deny,live_factory=deny)
        with patch('transitsense.console.get_json',side_effect=deny):yield svc,root,calls

def change(svc,**ex):return svc.dispatch('bus-walk-transfer',{'origin_id':'A','transfer_from_id':'X','transfer_to_id':'Y','destination_id':'B','depart_at':AT,'arrive_by':'09:15',**ex})

class ExplicitWalkingChangeQA(unittest.TestCase):
    def test_real_fixture_two_buses_mapped_transfer_and_buffer(self):
        with change_fixture() as (svc,root,calls):
            r=change(svc)
            self.assertEqual(r['status'],'ok',r)
            self.assertTrue(r['journeys'])
            j=r['journeys'][r['selected']]
            self.assertEqual([x['trip_id'] for x in j['legs']],['PRIVATE-FIRST','PRIVATE-CONNECTION'])
            self.assertEqual([(l['from_stop_id'],l['to_stop_id']) for l in j['legs']],[('A','X'),('Y','B')])
            self.assertEqual([l['geometry']['type'] for l in j['legs']],['gtfs_shape','gtfs_shape'])
            for l,name in zip(j['legs'],('first','second')):self.assertEqual(l['geometry']['path'],SHAPES[name])
            self.assertEqual(len(j['walks']),1)
            w=j['walks'][0];t=j['transfer']
            self.assertEqual(w['kind'],'transfer')
            self.assertEqual(t['kind'],'walking_stop_change')
            self.assertEqual(t['from_stop_id'],'X');self.assertEqual(t['to_stop_id'],'Y')
            self.assertGreater(w['origin_snap_m'],0);self.assertGreater(w['destination_snap_m'],0)
            self.assertNotEqual(w['path'][0],STOPS['X'][1]);self.assertNotEqual(w['path'][-1],STOPS['Y'][1])
            with closing(sqlite3.connect(root/'walk'/'walk.sqlite3')) as conn, conn:verify_path(conn,w['path'])
            self.assertGreater(t['assumed_gap_seconds'],0)
            self.assertEqual(t['buffer_seconds'],300)
            self.assertGreaterEqual(t['actual_connection_seconds'],t['min_total_seconds'])
            self.assertEqual(t['actual_wait_seconds'],t['actual_connection_seconds']-t['mapped_walk_seconds']-t['assumed_gap_seconds'])
            self.assertGreaterEqual(t['actual_wait_seconds'],300)
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_short_and_prohibited_connectors_not_returned(self):
        for variant in ({'short_only':True},{'forbidden':True},{'directed':False},{'graph_available':False}):
            with self.subTest(variant=variant),change_fixture(**variant) as (svc,root,calls):
                result=change(svc)
                self.assertIn(result['status'],('no_route','unsupported_walk','unavailable'),result)
                self.assertEqual(result.get('journeys',[]),[])
                self.assertEqual(calls,[])
                self.assertFalse(svc.memory_db.exists())

    def test_exact_four_stop_scope_rejects_invalid_and_live_requests(self):
        with change_fixture() as (svc,root,calls):
            for extra in ({'transfer_to_id':'X'},{'transfer_from_id':'A'},{'destination_id':'Y'},{'transfer_from_id':'missing'},{'live':True},{'remember':True},{'max_transfers':2}):
                r=change(svc,**extra)
                self.assertEqual(r['status'],'invalid_request',r)
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

if __name__=='__main__':unittest.main()
