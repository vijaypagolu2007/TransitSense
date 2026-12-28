"""Independent synthetic full-loopback exact-stop departure board fixture."""
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
from datetime import timedelta
import copy,json,unittest

import test_v11_walk_multimodal as v11
from test_v12_point_qa import NOW,EPOCH,snapshot
from test_map_snapshot import pos
from transitsense import gtfs,evidence,map_snapshot
from transitsense.console import ConsoleService

TRIPS=['PRIVATE-ESTIMATE','PRIVATE-CANCELED','PRIVATE-SKIPPED','PRIVATE-UNKNOWN','PRIVATE-OUTSIDE-4','PRIVATE-OUTSIDE-5']
STOP='B0'

def descriptor(i,**kw):
    return {'tripId':TRIPS[i],'routeId':'bus-route','startDate':'20261225','startTime':f'08:{5+i*5:02}:00','directionId':0,**kw}

def provider_data():
    # Each explicit identity includes service day, route, direction and start.
    positions=[]
    for i in (0,1,2):
        row=pos('PRIVATE-BOARD-'+str(i),'bus-route',stamp=EPOCH-5,lat=17.4,lon=78.501)
        row['vehicle']['trip']=descriptor(i)
        positions.append(row)
    def update(i,*,relationship=None,rows=None):
        desc=descriptor(i)
        if relationship:desc['scheduleRelationship']=relationship
        return {'id':'PRIVATE-UPDATE-'+str(i),'tripUpdate':{'timestamp':EPOCH-5,'trip':desc,'stopTimeUpdate':rows or []}}
    updates=[
        update(0,rows=[{'stopId':'B0','stopSequence':1,'departure':{'time':EPOCH+420}}]),
        update(1,relationship='CANCELED'),
        update(2,rows=[{'stopId':'B0','stopSequence':1,'scheduleRelationship':'SKIPPED'}]),
    ]
    return {map_snapshot.BUS_STATUS:{'ok':True,'feed_time':EPOCH-5},
            evidence.POSITIONS:snapshot(positions,'bus'),
            evidence.UPDATES:snapshot(updates,'bus')}

@contextmanager
def board_fixture():
    with TemporaryDirectory() as folder:
        root=Path(folder)
        stops=[('B0',v11.point(1,0)),('B1',v11.point(10,0)),('B2',v11.point(20,0))]
        trips=[(t,'Terminus',0) for t in TRIPS]
        times=[]
        for i,t in enumerate(TRIPS):
            times.extend([(t,'B0',1,f'08:{5+i*5:02}:00'),(t,'B1',2,f'08:{15+i*5:02}:00'),(t,'B2',3,f'08:{25+i*5:02}:00')])
        archive=v11.transit_fixture_archive(root,'bus',stops,trips,times)
        gtfs.build_index('bus',root/'bus.sqlite3',archive)
        upstream=provider_data();calls=[]
        def get(url):
            calls.append(url);return copy.deepcopy(upstream[url])
        def deny(*a,**k):raise AssertionError('Unauthorized model/provider')
        svc=ConsoleService(root,root/'board-memory.sqlite3',clock=lambda:NOW,model_factory=deny)
        with patch('transitsense.console.get_json',side_effect=get):
            yield svc,upstream,calls

class BoardIndependentQA(unittest.TestCase):
    def test_schedule_default_never_fetches_and_private_ids_hidden(self):
        with board_fixture() as (svc,up,calls):
            r=svc.dispatch('stop-board',{'stop_id':STOP})
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual(len(r['departures']),6)
            self.assertEqual(r['live_status'],'not_evaluated')
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())
            self.assertNotIn('PRIVATE-',json.dumps(r))

    def test_explicit_live_bounded_exact_occurrence_no_raw_identity(self):
        with board_fixture() as (svc,up,calls):
            r=svc.dispatch('stop-board',{'stop_id':STOP})
            live=svc.dispatch('stop-board',{'stop_id':STOP,'live':True})
            self.assertEqual(live['status'],'ok',live)
            self.assertEqual(live['live_checked_count'],4)
            self.assertEqual(live['live_check_limit'],4)
            self.assertEqual([x['departure'] for x in r['departures']],[x['departure'] for x in live['departures']])
            self.assertEqual([x['live_evidence']['status'] for x in live['departures']],
              ['provider_departure_estimate','provider_cancellation_reported','provider_board_stop_skipped_reported','unknown','not_checked','not_checked'])
            self.assertEqual(live['departures'][0]['live_evidence']['departure_estimate'],EPOCH+420)
            self.assertCountEqual(calls,[evidence.POSITIONS,evidence.UPDATES])
            serial=json.dumps(live)
            for forbidden in ('PRIVATE-','tripId','trip_id','bus-route','latitude','longitude','vehicle_id'):
                self.assertNotIn(forbidden,serial)
            before=list(calls)
            fresh_schedule=svc.dispatch('stop-board',{'stop_id':STOP})
            self.assertEqual(fresh_schedule,r)
            self.assertEqual(calls,before)
            self.assertFalse(svc.memory_db.exists())

    def test_live_time_override_rejected_without_provider(self):
        with board_fixture() as (svc,up,calls):
            for payload in ({'stop_id':STOP,'live':True,'depart_at':NOW.isoformat()},
                            {'stop_id':STOP,'live':1},
                            {'stop_id':'nonexistent','live':True}):
                self.assertEqual(svc.dispatch('stop-board',payload)['status'],'invalid_request')
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())

    def test_stale_and_wrong_stop_predictions_do_not_claim_service(self):
        for stale in (True,False):
            with self.subTest(stale=stale),board_fixture() as (svc,up,calls):
                if stale:
                    for url in (evidence.POSITIONS,evidence.UPDATES):up[url]['header']['timestamp']=EPOCH-900
                else:
                    up[evidence.UPDATES]['entity'][0]['tripUpdate']['stopTimeUpdate'][0]['stopId']='B1'
                live=svc.dispatch('stop-board',{'stop_id':STOP,'live':True})
                self.assertEqual(live['status'],'ok',live)
                self.assertEqual(live['departures'][0]['live_evidence']['status'],'unknown')
                self.assertNotIn('departure_estimate',live['departures'][0]['live_evidence'])
                self.assertFalse(svc.memory_db.exists())

if __name__=='__main__':unittest.main()
