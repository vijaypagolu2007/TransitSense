"""Independent v1.2 point decisions/explicit memory QA with fictional inputs."""
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import copy
import json
import unittest

import test_v11_walk_multimodal as v11
from transitsense import evidence, gtfs, map_snapshot
from transitsense.console import ConsoleService, BadRequest
from transitsense import multimodal

NOW=v11.NOW
AT=NOW.isoformat()
EPOCH=int(NOW.timestamp())
PRIVATE="PRIVATE-FIXTURE-VEHICLE-ID"


def create_fixture():
    """A real indexed fictional schedule supports two direct bus and one mixed route."""
    f=v11.MixedTemporalQATests(); f.setUp()
    f.bus.close()
    (f.root/'bus.sqlite3').unlink()
    # B2 and B3 are two different valid destination stops on an existing
    # mapped pedestrian segment. BT remains the first leg of the mixed route.
    bus=v11.transit_fixture_archive(f.root,'bus',
        [('B0',v11.point(1,0)),('B1',v11.point(20,0)),
         ('B2',v11.point(41,0)),('B3',v11.point(41.5,0))],
        [('BT','B1',0),('DIRECT-FAST','B2',0),('DIRECT-SLOW','B3',0)],
        [('BT','B0',1,'08:05:00'),('BT','B1',2,'08:15:00'),
         ('DIRECT-FAST','B0',1,'08:05:00'),('DIRECT-FAST','B2',2,'08:25:00'),
         ('DIRECT-SLOW','B0',1,'08:10:00'),('DIRECT-SLOW','B3',2,'08:40:00')])
    gtfs.build_index('bus',f.root/'bus.sqlite3',bus)
    (f.root/'walk'/'walk.sqlite3').unlink()
    f.graph=v11.create_walk_graph(f.root/'walk',f.nodes+[v11.node(9,41.5,0)],
          [v11.way([1,2]),v11.way([3,4,5,6]),v11.way([7,9,8])])
    return f


def snapshot(items,mode,stamp=EPOCH-5):
    return {'header':{'timestamp':str(stamp),'feedVersion':mode+'-fixture',
                      'incrementality':'FULL_DATASET'},'entity':items}


def cancellation(stamp=EPOCH-5,trip='DIRECT-FAST',start='08:05:00'):
    return {'id':PRIVATE,'tripUpdate':{'timestamp':stamp,'trip':{
        'tripId':trip,'routeId':'bus-route','startDate':'20261225',
        'startTime':start,'directionId':0,'scheduleRelationship':'CANCELED'}}}


def payloads(*,cancel=True,stale=False):
    stamp=EPOCH-120 if stale else EPOCH-5
    return {map_snapshot.BUS_STATUS:{'ok':True,'feed_time':stamp},
            evidence.POSITIONS:snapshot([], 'bus',stamp),
            evidence.UPDATES:snapshot([cancellation(stamp)] if cancel else [],'bus',stamp),
            evidence.METRO_ALERTS:snapshot([],'metro',stamp),
            evidence.METRO_STATUS:{'network':'hyderabad','ok':True,'feed_time':stamp,
                                    'sources':[{'ok':True,'fetched_at':stamp}],'alerts':0}}


@contextmanager
def service_fixture(*,cancel=True,stale=False):
    f=create_fixture()
    calls=[]; upstream=payloads(cancel=cancel,stale=stale)
    def fetch(url):
        calls.append(url)
        return copy.deepcopy(upstream[url])
    def reject(*args,**kwargs):
        raise AssertionError('Model request never authorized')
    svc=ConsoleService(f.root,f.root/'point-memory.sqlite3',walk_dir=f.root/'walk',
        shape_dir=f.root/'missing-shapes',clock=lambda:NOW,model_factory=reject)
    try:
        with patch('transitsense.multimodal._load_interchanges', return_value=f.transfers),patch('transitsense.console.get_json',side_effect=fetch):
            yield svc,f,calls,upstream
    finally:f.doCleanups()


def request_payload(f,**extra):
    return {'origin':{**f.origin,'name':'Fixture Origin'},'destination':{**f.destination,'name':'Fixture Destination'},
            'depart_at':AT,'arrive_by':'09:15',**extra}


class CandidateDecisionQATests(unittest.TestCase):
    def test_three_candidates_exact_schedule_and_one_fetch_per_source(self):
        with service_fixture() as (svc,f,calls,_):
            offline=svc.dispatch('multimodal',request_payload(f))
            self.assertEqual(len(offline['journeys']),3,offline)
            self.assertEqual([j['legs'][0]['trip_id'] for j in offline['journeys']],
                             ['DIRECT-FAST','DIRECT-SLOW','BT'])
            self.assertEqual(calls,[])
            self.assertFalse(svc.memory_db.exists())
            live=svc.dispatch('multimodal',request_payload(f,live=True))
            self.assertEqual(len(live['candidate_evidence']),4)
            self.assertCountEqual(calls,list(evidence.SOURCES))
            self.assertNotIn(PRIVATE,json.dumps(live))
            self.assertFalse(svc.memory_db.exists())
            self.assertEqual([j['arrival'] for j in offline['journeys']],[j['arrival'] for j in live['journeys']])
            self.assertEqual(live['decision']['schedule_best_index'],0)
            self.assertEqual(live['decision']['recommended_index'],1,live['decision'])
            self.assertEqual(live['selected'],1)
            affected=[r for r in live['candidate_evidence'] if r['candidate_index']==0]
            self.assertEqual(affected[0]['evidence']['status'],'provider_cancellation_reported')

    def test_stale_cancellation_does_not_block_schedule_best(self):
        with service_fixture(stale=True) as (svc,f,calls,_):
            live=svc.dispatch('multimodal',request_payload(f,live=True))
            self.assertEqual(live['decision']['schedule_best_index'],0)
            self.assertEqual(live['selected'],0,live['decision'])
            self.assertFalse(any(r['evidence']['status']=='provider_cancellation_reported'
                                 for r in live['candidate_evidence']))
            self.assertCountEqual(calls,list(evidence.SOURCES))
            self.assertFalse(svc.memory_db.exists())

    def test_all_exactly_cancelled_no_recommended_alternative(self):
        with service_fixture() as (svc,f,calls,upstream):
            upstream[evidence.UPDATES]=snapshot([cancellation(),cancellation(trip='DIRECT-SLOW',start='08:10:00'),cancellation(trip='BT')],'bus')
            response=svc.dispatch('multimodal',request_payload(f,live=True))
            self.assertEqual(response['decision']['state'],'confirmed_disruption_no_feasible_alternative',response['decision'])
            self.assertIsNone(response['decision']['recommended_index'])
            self.assertEqual(response['decision']['schedule_best_index'],0)
            self.assertTrue(all(a['disrupted'] for a in response['decision']['candidate_assessments']))
            self.assertCountEqual(calls,list(evidence.SOURCES))
            self.assertFalse(svc.memory_db.exists())

    def test_no_live_does_not_reclassify_from_cached_feed(self):
        with service_fixture() as (svc,f,calls,_):
            live=svc.dispatch('multimodal',request_payload(f,live=True))
            self.assertEqual(live['selected'],1)
            previous_calls=list(calls)
            offline=svc.dispatch('multimodal',request_payload(f,live=False))
            self.assertEqual(offline['selected'],0)
            self.assertEqual(offline['candidate_evidence'],[])
            self.assertEqual(offline['live_evidence']['status'],'not_evaluated')
            self.assertEqual(calls,previous_calls)
            self.assertFalse(svc.memory_db.exists())




class PointMemoryQATests(unittest.TestCase):
    def save(self,svc,f,**extra):
        p=request_payload(f);p.pop('depart_at')
        response=svc.dispatch('save-point-commute',{'name':'College',**p,
                                                     'depart_time':'08:00',**extra})
        self.assertEqual(response['status'],'ok',response)
        return response['commute']

    def check(self,svc,profile,**extra):
        return svc.dispatch('check-point-commute',{'name':profile['name'],
                            'depart_at':AT,'revision':profile['revision'],**extra})

    def history(self,svc,profile):
        response=svc.dispatch('point-history',{'name':profile['name']})
        self.assertEqual(response['status'],'ok',response)
        return response['history']

    def test_save_check_remember_history_forget_are_separate(self):
        with service_fixture() as (svc,f,calls,_):
            self.assertEqual(svc.state()['point_commutes'],[])
            self.assertFalse(svc.memory_db.exists())
            profile=self.save(svc,f)
            self.assertEqual(svc.state()['point_commutes'],[profile])
            self.assertEqual(svc.state()['commutes'],[])
            saved_bytes=svc.memory_db.read_bytes()
            r=self.check(svc,profile)
            self.assertEqual(r['status'],'ok',r)
            self.assertTrue(r['saved_profile'])
            self.assertEqual(r['point_history'],[])
            self.assertEqual(self.history(svc,profile),[])
            self.assertEqual(svc.memory_db.read_bytes(),saved_bytes)
            self.assertEqual(calls,[])
            remembered=self.check(svc,profile,remember=True)
            self.assertEqual(remembered['status'],'ok',remembered)
            self.assertTrue(remembered['remember_result']['recorded'],remembered)
            h=self.history(svc,profile)
            self.assertEqual(len(h),1)
            self.assertEqual(h[0]['checked_at'],EPOCH)
            serialized=json.dumps(h)
            for private in ('Fixture Origin','Fixture Destination','latitude','longitude',
                            'origin_lat','destination_lon','trip_id','arrival_window','board_prediction',PRIVATE):
                self.assertNotIn(private,serialized)
            self.assertEqual(calls,[])
            another=self.check(svc,profile,remember=True)
            self.assertFalse(another['remember_result']['recorded'])
            self.assertEqual(self.history(svc,profile),h)
            self.assertEqual(calls,[])
            removed=svc.dispatch('forget-point-commute',{'name':profile['name'],'revision':profile['revision']})
            self.assertTrue(removed['forgotten'],removed)
            self.assertEqual(svc.state()['point_commutes'],[])
            self.assertEqual(svc.dispatch('point-history',{'name':profile['name']})['status'],'invalid_request')

    def test_edited_profile_invalidates_stale_revision_and_past_history(self):
        with service_fixture() as (svc,f,calls,_):
            before=self.save(svc,f)
            self.assertEqual(self.check(svc,before,remember=True)['status'],'ok')
            after=self.save(svc,f,arrive_by='09:00')
            self.assertNotEqual(before['revision'],after['revision'])
            self.assertEqual(self.history(svc,after),[])
            rejected=self.check(svc,before,live=True,remember=True)
            self.assertNotEqual(rejected['status'],'ok',rejected)
            self.assertEqual(calls,[])
            self.assertEqual(self.history(svc,after),[])
            stale_forget=svc.dispatch('forget-point-commute',{'name':before['name'],'revision':before['revision']})
            self.assertNotEqual(stale_forget['status'],'ok',stale_forget)
            self.assertEqual(svc.state()['point_commutes'],[after])

    def test_explicit_boolean_remember_and_unknown_fields_fail_closed(self):
        with service_fixture() as (svc,f,calls,_):
            profile=self.save(svc,f)
            original=svc.memory_db.read_bytes()
            for kwargs in ({'remember':'true'},{'remember':1},{'live':1},
                           {'remember':True,'history':{'private':'data'}}):
                r=self.check(svc,profile,**kwargs)
                self.assertEqual(r['status'],'invalid_request',r)
            # Mutations require a revision from the explicitly selected view.
            self.assertEqual(svc.dispatch('check-point-commute',{'name':profile['name'],'remember':True})['status'],'invalid_request')
            self.assertEqual(svc.dispatch('forget-point-commute',{'name':profile['name']})['status'],'invalid_request')
            self.assertEqual(calls,[])
            self.assertEqual(svc.memory_db.read_bytes(),original)

    def test_same_scope_comparison_not_confused_by_time_override(self):
        with service_fixture() as (svc,f,calls,_):
            p=self.save(svc,f)
            first=self.check(svc,p,remember=True)
            self.assertTrue(first['remember_result']['recorded'],first)
            same=self.check(svc,p)
            self.assertTrue(same['observation_change']['comparable'],same['observation_change'])
            self.assertFalse(same['observation_change']['changed'])
            changed=self.check(svc,p,depart_at=(NOW+timedelta(minutes=1)).isoformat())
            self.assertFalse(changed['observation_change']['comparable'],changed['observation_change'])
            self.assertEqual(calls,[])

    def test_historical_only_and_current_recheck_never_read_old_live_as_current(self):
        with service_fixture() as (svc,f,calls,_):
            p=self.save(svc,f)
            first=self.check(svc,p,live=True,remember=True)
            self.assertEqual(first['status'],'ok',first)
            self.assertTrue(first['remember_result']['recorded'])
            self.assertEqual(first['selected'],1)
            # Explicit schedule-only recheck must not treat prior cancellation
            # or prior recommendation as live facts or silently write history.
            current=self.check(svc,p,live=False)
            self.assertEqual(current['selected'],0)
            self.assertEqual(current['candidate_evidence'],[])
            self.assertTrue(current['previous_observation']['historical_only'])
            self.assertEqual(current['previous_observation']['checked_at'],EPOCH)
            self.assertEqual(len(current['point_history']),1)
            self.assertCountEqual(calls,list(evidence.SOURCES))
if __name__=='__main__':unittest.main()
