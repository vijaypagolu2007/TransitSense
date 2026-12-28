"""Independent v1.3 integration gate; fictional indexes and mutable feed clock."""
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
import copy
import json
import unittest

from test_v12_point_qa import create_fixture, snapshot, cancellation, PRIVATE, NOW, AT
from transitsense.console import ConsoleService
from transitsense import evidence, map_snapshot


class WatchFixtureClock:
    def __init__(self):
        self.wall=NOW-timedelta(minutes=20)
        self.mono=1000.0
    def advance(self, seconds):
        self.wall+=timedelta(seconds=seconds)
        self.mono+=seconds
    def monotonic(self):
        return self.mono
    @property
    def epoch(self):return int(self.wall.timestamp())


@contextmanager
def watch_fixture():
    f=create_fixture()
    c=WatchFixtureClock()
    calls=[]
    provider={'cancel':False,'stale':False,'unavailable':False}
    def fetch(url):
        calls.append(url)
        if provider['unavailable']:raise RuntimeError('PRIVATE-FIXTURE-ERROR')
        stamp=c.epoch-(900 if provider['stale'] else 5)
        # Same-route, exact GTFS identity for DIRECT-FAST; no predictions/ETAs.
        values={map_snapshot.BUS_STATUS:{'ok':True,'feed_time':stamp},
                evidence.POSITIONS:snapshot([], 'bus',stamp),
                evidence.UPDATES:snapshot([cancellation(stamp)] if provider['cancel'] else [],'bus',stamp),
                evidence.METRO_ALERTS:snapshot([],'metro',stamp),
                evidence.METRO_STATUS:{'network':'hyderabad','ok':True,'feed_time':stamp,
                                       'sources':[{'ok':True,'fetched_at':stamp}],'alerts':0}}
        return copy.deepcopy(values[url])
    def reject(*args,**kwargs):
        raise AssertionError('Model request never authorized')
    service=ConsoleService(f.root,f.root/'watch-memory.sqlite3',walk_dir=f.root/'walk',
                           shape_dir=f.root/'missing-shapes',clock=lambda:c.wall,
                           watch_clock=c.monotonic,model_factory=reject)
    try:
        # Substitute clock in the console module only, not global time or
        # planner timing; cache expiry and watch cadence advance deterministically.
        with patch('transitsense.multimodal._load_interchanges', return_value=f.transfers),patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.console.time',SimpleNamespace(monotonic=c.monotonic)):
            yield service,f,c,calls,provider
    finally:f.doCleanups()


def save_profile(svc,f,name='Watch Campus'):
    result=svc.dispatch('save-point-commute',{'name':name,'origin':{**f.origin,'name':'Fixture Origin'},
                'destination':{**f.destination,'name':'Fixture Destination'},'depart_time':'08:00','arrive_by':'09:15'})
    assert result['status']=='ok',result
    return result['commute']


def start(svc,p,**extra):
    return svc.dispatch('watch-start',{'name':p['name'],'revision':p['revision'],'depart_at':AT,**extra})


def check(svc,w):return svc.dispatch('watch-refresh',{'id':w['id']})


class WatchIntegrationQA(unittest.TestCase):
    def test_real_index_cancel_rerank_and_recovery_not_persisted(self):
        with watch_fixture() as (svc,f,c,calls,provider):
            profile=save_profile(svc,f); memory=svc.memory_db.read_bytes()
            first=start(svc,profile);self.assertEqual(first['status'],'ok',first);w=first['watch']
            self.assertEqual(calls,[]);self.assertEqual(svc.memory_db.read_bytes(),memory)
            baseline=check(svc,w)
            self.assertEqual(baseline['status'],'ok',baseline)
            self.assertEqual(baseline['result']['decision']['recommended_index'],0)
            self.assertCountEqual(calls,list(evidence.SOURCES))
            c.advance(60);provider['cancel']=True
            disrupted=check(svc,w)
            self.assertEqual(disrupted['status'],'ok',disrupted)
            self.assertEqual(disrupted['result']['decision']['recommended_index'],1,disrupted['result']['decision'])
            self.assertEqual(disrupted['watch']['id'],w['id'])
            self.assertEqual(disrupted['change']['kind'],'disruption_reported')
            self.assertTrue(disrupted['change']['recommendation_changed'])
            self.assertEqual(len(calls),8)
            c.advance(60)
            repeated=check(svc,w)
            self.assertEqual(repeated['status'],'ok',repeated)
            self.assertEqual(repeated['result']['decision']['recommended_index'],1)
            self.assertIsNone(repeated['change'])
            self.assertEqual(repeated['watch']['events'],disrupted['watch']['events'],'timestamp-only refresh created duplicate event')
            c.advance(60);provider['stale']=True
            stale=check(svc,w)
            self.assertEqual(stale['status'],'ok',stale)
            self.assertEqual(stale['change']['kind'],'evidence_lost')
            self.assertIn('does not mean',stale['change']['detail'])
            self.assertFalse(any(x['evidence']['status']=='provider_cancellation_reported' for x in stale['result']['candidate_evidence']))
            c.advance(60);provider['cancel']=False;provider['stale']=False
            recovered=check(svc,w)
            self.assertEqual(recovered['status'],'ok',recovered)
            self.assertEqual(recovered['change']['kind'],'evidence_recovered')
            self.assertIn('does not establish service restoration',recovered['change']['detail'])
            self.assertEqual(svc.dispatch('point-history',{'name':profile['name']})['history'],[])
            self.assertEqual(svc.memory_db.read_bytes(),memory)
            serialized=json.dumps(recovered['watch'])
            for private in ('PRIVATE-FIXTURE-','Fixture Origin','Fixture Destination','DIRECT-FAST','DIRECT-SLOW','trip_id','longitude','latitude'):
                self.assertNotIn(private,serialized)
            self.assertEqual(len(calls),20)
            self.assertEqual(set(calls),set(evidence.SOURCES))
            self.assertEqual(svc.dispatch('watch-stop',{'id':w['id']})['status'],'ok')
            self.assertNotEqual(check(svc,w)['status'],'ok')
            self.assertEqual(len(calls),20)

    def test_rate_limit_and_stop_restart_global_cooldown(self):
        with watch_fixture() as (svc,f,c,calls,_):
            p=save_profile(svc,f);w=start(svc,p)['watch']
            self.assertEqual(check(svc,w)['status'],'ok')
            self.assertEqual(check(svc,w)['status'],'watch_wait')
            self.assertEqual(len(calls),4)
            self.assertEqual(svc.dispatch('watch-stop',{'id':w['id']})['status'],'ok')
            other=start(svc,p);self.assertEqual(other['status'],'ok',other)
            self.assertNotEqual(w['id'],other['watch']['id'])
            self.assertEqual(check(svc,other['watch'])['status'],'watch_wait')
            c.advance(59);self.assertEqual(check(svc,other['watch'])['status'],'watch_wait')
            self.assertEqual(len(calls),4)
            c.advance(1);self.assertEqual(check(svc,other['watch'])['status'],'ok')
            self.assertEqual(len(calls),8)
            self.assertNotEqual(check(svc,w)['status'],'ok')
            self.assertEqual(len(calls),8)

    def test_busy_tab_and_revision_guard_and_unknown_fields(self):
        with watch_fixture() as (svc,f,c,calls,_):
            p=save_profile(svc,f);w=start(svc,p)['watch']
            self.assertEqual(start(svc,p)['status'],'watch_busy')
            for action,data in [('watch-refresh',{'id':w['id'],'live':False}),('watch-refresh',{'id':'wrong-id'}),('watch-stop',{'id':'wrong-id'})]:
                self.assertNotEqual(svc.dispatch(action,data)['status'],'ok')
            self.assertEqual(calls,[])
            changed=svc.dispatch('save-point-commute',{'name':p['name'],'origin':p['origin'],'destination':p['destination'], 'depart_time':'08:00','arrive_by':'09:00'})
            self.assertEqual(changed['status'],'ok',changed)
            self.assertNotEqual(changed['commute']['revision'],p['revision'])
            self.assertNotEqual(check(svc,w)['status'],'ok')
            self.assertNotEqual(start(svc,p)['status'],'ok')
            self.assertEqual(calls,[])

    def test_idle_and_departure_expire_without_calls(self):
        with watch_fixture() as (svc,f,c,calls,_):
            p=save_profile(svc,f);w=start(svc,p)['watch']
            c.advance(151)
            self.assertEqual(check(svc,w)['status'],'watch_ended')
            self.assertEqual(calls,[])
            w=start(svc,p)['watch']
            c.advance(20*60)
            self.assertEqual(check(svc,w)['status'],'watch_ended')
            self.assertEqual(calls,[])
            self.assertNotEqual(start(svc,p)['status'],'ok')

    def test_expiry_during_local_plan_blocks_all_provider_calls(self):
        from transitsense.multimodal import plan_multimodal as original
        with watch_fixture() as (svc,f,c,calls,_):
            w=start(svc,save_profile(svc,f))['watch']
            def slow_plan(*args,**kwargs):
                plan=original(*args,**kwargs)
                c.advance(1200)
                return plan
            with patch('transitsense.multimodal.plan_multimodal',side_effect=slow_plan):
                result=check(svc,w)
            self.assertEqual(result['status'],'watch_ended',result)
            self.assertEqual(calls,[])

    def test_expiry_during_first_upstream_blocks_remaining_calls(self):
        with watch_fixture() as (svc,f,c,calls,_):
            w=start(svc,save_profile(svc,f))['watch']
            def slow_fetch(url):
                calls.append(url)
                c.advance(1200)
                return {}
            with patch('transitsense.console.get_json',side_effect=slow_fetch):
                result=check(svc,w)
            self.assertEqual(result['status'],'watch_ended',result)
            self.assertEqual(len(calls),1,calls)

if __name__=='__main__':unittest.main()
