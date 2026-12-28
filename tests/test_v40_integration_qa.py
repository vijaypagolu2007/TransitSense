"""Independent loopback/API fixture with real GTFS and synthetic feed JSON."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
from test_v30_integration import change_fixture
from test_v13_watch_qa import WatchFixtureClock
from test_v12_point_qa import AT,snapshot
from test_v16_transfer_qa import cancel
from transitsense import evidence,map_snapshot
from transitsense.console import ConsoleService
import copy,json,unittest

@contextmanager
def decision_fixture():
    with change_fixture() as (_,root,_):
        c=WatchFixtureClock();calls=[];state={'cancel':True,'stale':False,'wrong':False}
        def fetch(url):
            calls.append(url);stamp=c.epoch-(900 if state['stale'] else 5)
            entities=[]
            if state['cancel']:
                row=cancel('PRIVATE-FIRST','r1','08:05:00')
                if state['wrong']:row['tripUpdate']['trip']['tripId']='OTHER-TRIP'
                row['tripUpdate']['timestamp']=stamp;entities.append(row)
            return copy.deepcopy({map_snapshot.BUS_STATUS:{'ok':True,'feed_time':stamp},evidence.POSITIONS:snapshot([],'bus',stamp),evidence.UPDATES:snapshot(entities,'bus',stamp)}[url])
        def deny(*a,**kw):raise AssertionError('Unauthorized model')
        svc=ConsoleService(root,root/'auto-memory.sqlite3',walk_dir=root/'walk',shape_dir=root/'shapes',clock=lambda:c.wall,model_factory=deny)
        with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.console.time',SimpleNamespace(monotonic=c.monotonic)):
            yield svc,c,calls,state

PAYLOAD={'origin_id':'A','destination_id':'B','depart_at':AT,'arrive_by':'09:15'}
SAVE={'name':'Actual fixture commute','origin_id':'A','destination_id':'B','depart_time':'08:00','arrive_by':'09:15'}
class AutoDecisionQA(unittest.TestCase):
    def test_exact_disruption_and_unknown_freshness(self):
        with decision_fixture() as (svc,c,calls,state):
            schedule=svc.dispatch('auto-bus-decision',{**PAYLOAD,'live':False})
            self.assertEqual(schedule['decision']['state'],'schedule_only',schedule)
            self.assertEqual(calls,[]);self.assertFalse(svc.memory_db.exists())
            d=svc.dispatch('auto-bus-decision',{**PAYLOAD,'live':True})
            self.assertEqual(d['decision']['state'],'alternative_recommended',d)
            self.assertEqual(d['decision']['schedule_best_index'],0);self.assertEqual(d['decision']['recommended_index'],1)
            self.assertEqual(set(calls),{evidence.POSITIONS,evidence.UPDATES});self.assertEqual(len(calls),2)
            self.assertFalse(svc.memory_db.exists())
            c.advance(60);state['stale']=True
            stale=svc.dispatch('auto-bus-decision',{**PAYLOAD,'live':True})
            self.assertEqual(stale['decision']['recommended_index'],0,stale)
            self.assertFalse(stale['decision']['candidate_assessments'][0]['disrupted'])
            c.advance(60);state['stale']=False;state['wrong']=True
            wrong=svc.dispatch('auto-bus-decision',{**PAYLOAD,'live':True})
            self.assertEqual(wrong['decision']['recommended_index'],0,wrong)
            count=len(calls)
            reject=svc.dispatch('auto-bus-decision',{**PAYLOAD,'depart_at':'2026-12-24T08:00:00+05:30','live':True})
            self.assertEqual(reject['status'],'invalid_request');self.assertEqual(len(calls),count)
    def test_explicit_memory_and_revision(self):
        with decision_fixture() as (svc,c,calls,state):
            self.assertEqual(svc.dispatch('list-auto-commutes',{})['profiles'],[])
            self.assertFalse(svc.memory_db.exists())
            p=svc.dispatch('save-auto-commute',SAVE)['profile'];scope={'name':p['name'],'revision':p['revision']}
            check={**scope,'depart_at':AT,'live':False,'remember':False}
            self.assertEqual(svc.dispatch('check-auto-commute',check)['decision']['state'],'schedule_only')
            self.assertEqual(svc.dispatch('auto-commute-history',scope)['history'],[])
            self.assertEqual(calls,[])
            d=svc.dispatch('check-auto-commute',{**check,'remember':True,'live':True})
            self.assertEqual(d['decision']['state'],'alternative_recommended')
            history=svc.dispatch('auto-commute-history',scope)['history'];self.assertEqual(len(history),1)
            h=json.dumps(history);self.assertNotIn('PRIVATE-',h);self.assertNotIn('trip_id',h);self.assertNotIn('"path"',h);self.assertNotIn('vehicle_id',h)
            replacement=svc.dispatch('save-auto-commute',{**SAVE,'expected_revision':p['revision'],'depart_time':'08:01'})['profile']
            self.assertNotEqual(p['revision'],replacement['revision'])
            n=len(calls);self.assertEqual(svc.dispatch('check-auto-commute',{**check,'live':True})['status'],'invalid_request');self.assertEqual(len(calls),n)
            q={'name':replacement['name'],'revision':replacement['revision']}
            self.assertEqual(svc.dispatch('auto-commute-history',q)['history'],[])
            self.assertTrue(svc.dispatch('forget-auto-commute',q)['forgotten'])
            self.assertEqual(svc.dispatch('list-auto-commutes',{})['profiles'],[])
if __name__=='__main__':unittest.main()
