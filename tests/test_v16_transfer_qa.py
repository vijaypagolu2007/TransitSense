"""Independent v1.6 synthetic two-bus transfer, exact-stop and live evidence verification."""
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch
from zipfile import ZipFile
import copy, unittest
import test_v11_walk_multimodal as v11
from test_v12_point_qa import NOW, AT, EPOCH, payloads, snapshot
from test_v15_access_qa import fixture_places
from transitsense import gtfs,evidence,map_snapshot
from transitsense.console import ConsoleService

@contextmanager
def transfer_fixture():
    f=v11.MixedTemporalQATests();f.setUp();f.bus.close()
    (f.root/'bus.sqlite3').unlink()
    p=v11.transit_fixture_archive(f.root,'bus',
        [('B0',v11.point(1,0)),('B1',v11.point(20,0)),('B2',v11.point(41,0)),('B-other',v11.point(20,0))],
        [('FIRST','B1',0),('TOO-SOON','B2',0),('SECOND','B2',0),('WRONG-STOP','B2',0)],
        [('FIRST','B0',1,'08:05:00'),('FIRST','B1',2,'08:15:00'),
         ('TOO-SOON','B1',1,'08:18:00'),('TOO-SOON','B2',2,'08:30:00'),
         ('SECOND','B1',1,'08:25:00'),('SECOND','B2',2,'08:45:00'),
         ('WRONG-STOP','B-other',1,'08:20:00'),('WRONG-STOP','B2',2,'08:39:00')])
    with ZipFile(p) as z: files={n:z.read(n) for n in z.namelist()}
    files['routes.txt']=v11.csv_text([['route_id','route_short_name','route_long_name'],['route1','101','First bus'],['route2','202','Second bus'],['other','303','Other bus']])
    files['trips.txt']=v11.csv_text([['trip_id','route_id','service_id','trip_headsign','direction_id'],['FIRST','route1','weekday','B1',0],['TOO-SOON','route2','weekday','B2',0],['SECOND','route2','weekday','B2',0],['WRONG-STOP','other','weekday','B2',0]])
    with ZipFile(p,'w') as z:
        for n,b in files.items():z.writestr(n,b)
    gtfs.build_index('bus',f.root/'bus.sqlite3',p)
    calls=[];up=payloads(cancel=False)
    def fetch(url):calls.append(url);return copy.deepcopy(up[url])
    def model(*a,**k):raise AssertionError('Unauthorized model')
    service=ConsoleService(f.root,f.root/'point-memory.sqlite3',walk_dir=f.root/'walk',shape_dir=f.root/'missing-shapes',clock=lambda:NOW,model_factory=model)
    try:
        with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.places.search_places',side_effect=fixture_places):
            yield service,f,calls,up
    finally:f.doCleanups()

def req(f,**ex):
    return {'origin':{**f.origin,'name':'Origin'},'destination':{**f.destination,'name':'Destination'},'depart_at':AT,'arrive_by':'09:15','network':'bus_only',**ex}

def cancel(trip,route,start):
    return {'id':'PRIVATE-TRANSFER','tripUpdate':{'timestamp':EPOCH-5,'trip':{'tripId':trip,'routeId':route,'startDate':'20261225','startTime':start,'directionId':0,'scheduleRelationship':'CANCELED'}}}
def positions(up):
    from test_map_snapshot import pos
    rows=[pos('first','route1',lat=17.4,lon=78.501,stamp=EPOCH-5),pos('second','route2',lat=17.4,lon=78.520,stamp=EPOCH-5),pos('other','other',lat=17.401,lon=78.521,stamp=EPOCH-5)]
    up[evidence.POSITIONS]=snapshot(rows,'bus')

def verify_journey(j):
    legs=j['legs']
    assert j['transfers']==1
    assert [l['trip_id'] for l in legs]==['FIRST','SECOND'],legs
    assert [l['route_id'] for l in legs]==['route1','route2']
    assert legs[0]['to_stop_id']==legs[1]['from_stop_id']=='B1'
    t=datetime.fromisoformat
    assert (t(legs[1]['departure'])-t(legs[0]['arrival'])).total_seconds()>=300
    assert [w['kind'] for w in j['walks']]==['access','egress'],j['walks']
    transfer=j['transfer']
    assert transfer['kind']=='same_stop_wait'
    assert transfer['from_stop_id']==transfer['to_stop_id']=='B1'
    assert transfer['buffer_seconds']>=300
    assert transfer['actual_minimum_wait_seconds']==600
    assert transfer['departure']==legs[0]['arrival'] and transfer['arrival']==legs[1]['departure']
    assert 'path' not in transfer
    assert transfer['station_access_allowance_seconds']==0
    assert t(j['walks'][0]['arrival'])<=t(legs[0]['departure'])
    assert t(j['walks'][-1]['departure'])>=t(legs[-1]['arrival'])
    assert t(j['arrival'])>=t(j['walks'][-1]['arrival'])

class TransferQA(unittest.TestCase):
    def test_opt_in_and_same_stop_not_inferred(self):
        with transfer_fixture() as (svc,f,calls,up):
            baseline=svc.dispatch('multimodal',req(f))
            self.assertEqual(baseline['status'],'no_route',baseline)
            result=svc.dispatch('multimodal',req(f,bus_transfers=1))
            self.assertEqual(result['status'],'ok',result)
            self.assertEqual(len(result['journeys']),1)
            verify_journey(result['journeys'][0])
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_exact_two_route_snapshot(self):
        with transfer_fixture() as (svc,f,calls,up):
            positions(up)
            result=svc.dispatch('multimodal',req(f,bus_transfers=1))
            route_ids=[l['route_id'] for l in result['journeys'][0]['legs']]
            self.assertEqual(calls,[])
            snap=svc.dispatch('map-snapshot',{'mode':'bus','live':True,'route_ids':route_ids})
            self.assertEqual(snap['status'],'fresh_observations',snap)
            self.assertEqual({r['route_id'] for r in snap['observations']},{'route1','route2'})
            self.assertEqual(snap['other_indexed_route_count'],1)
            self.assertCountEqual(calls,list(map_snapshot.SOURCES))
            self.assertFalse(svc.memory_db.exists())

    def test_unauthorized_network_scope_rejected(self):
        with transfer_fixture() as (svc,f,calls,up):
            for ex in ({'bus_transfers':True},{'bus_transfers':2},{'network':'bus_metro','bus_transfers':1}):
                self.assertEqual(svc.dispatch('multimodal',req(f,live=True,**ex))['status'],'invalid_request')
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_live_cancellation_either_exact_leg_blocks_recommendation(self):
        for trip,route,start in [('FIRST','route1','08:05:00'),('SECOND','route2','08:25:00')]:
            with self.subTest(trip=trip),transfer_fixture() as (svc,f,calls,up):
                up[evidence.UPDATES]=snapshot([cancel(trip,route,start)],'bus')
                result=svc.dispatch('multimodal',req(f,bus_transfers=1,live=True))
                self.assertEqual(result['status'],'ok',result)
                self.assertIsNone(result['decision']['recommended_index'],result['decision'])
                evidence_rows=result['candidate_evidence']
                statuses=[r['evidence']['status'] for r in evidence_rows]
                self.assertIn('provider_cancellation_reported',statuses)
                self.assertFalse(svc.memory_db.exists())
                self.assertEqual(len(calls),len(set(calls)))

if __name__=='__main__':unittest.main()
