"""Independent v1.7 saved transfer and mapped-access integration on fictional data."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch
import copy,json,unittest
from test_v16_transfer_qa import transfer_fixture,verify_journey,cancel
from test_v13_watch_qa import WatchFixtureClock
from test_v12_point_qa import AT,snapshot,payloads
from test_v15_access_qa import LANDMARKS,exact_landmark,suggestions,plan_point
from transitsense.console import ConsoleService
from transitsense import evidence,map_snapshot

@contextmanager
def saved_transfer_fixture():
    with transfer_fixture() as (_,f,_,_):
        c=WatchFixtureClock();calls=[]
        state={'cancel':None,'stale':False,'unavailable':False}
        def fetch(url):
            calls.append(url)
            if state['unavailable']:raise RuntimeError('PRIVATE-FIXTURE-ERROR')
            stamp=c.epoch-(900 if state['stale'] else 5)
            entities=[]
            if state['cancel']:
                row=cancel(*state['cancel']);row['tripUpdate']['timestamp']=stamp;entities.append(row)
            sources={map_snapshot.BUS_STATUS:{'ok':True,'feed_time':stamp},
                     evidence.POSITIONS:snapshot([], 'bus',stamp),
                     evidence.UPDATES:snapshot(entities,'bus',stamp),
                     evidence.METRO_ALERTS:snapshot([],'metro',stamp),
                     evidence.METRO_STATUS:{'network':'hyderabad','ok':True,'feed_time':stamp,'sources':[{'ok':True,'fetched_at':stamp}],'alerts':0}}
            return copy.deepcopy(sources[url])
        def deny(*a,**k):raise AssertionError('Unauthorized model')
        svc=ConsoleService(f.root,f.root/'saved-transfer-memory.sqlite3',walk_dir=f.root/'walk',
            shape_dir=f.root/'missing-shapes',clock=lambda:c.wall,watch_clock=c.monotonic,model_factory=deny)
        with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.console.time',SimpleNamespace(monotonic=c.monotonic)):
            yield svc,f,c,calls,state

def selected_payload(svc,name='Fixture Transfer',transfers=1):
    base={'name':name,'network':'bus_only','bus_transfers':transfers,'depart_time':'08:00','arrive_by':'09:15','access_points':{}}
    for side,label in [('origin','Fixture West Hall'),('destination','Fixture East Hall')]:
        landmark=LANDMARKS[label]
        reply=suggestions(svc,landmark,side)
        assert reply['status']=='ok' and reply['candidates'],reply
        chosen=reply['candidates'][0]
        base[side]=plan_point(chosen)
        base['access_points'][side]={'landmark':exact_landmark(landmark),'gap_m':round(chosen['straight_line_m'])}
    return base

def save(svc,**kwargs):
    body=selected_payload(svc,**kwargs)
    result=svc.dispatch('save-point-commute',body)
    assert result['status']=='ok',result
    return result['commute']

def check(svc,p,**ex):return svc.dispatch('check-point-commute',{'name':p['name'],'revision':p['revision'],'depart_at':AT,**ex})
def start(svc,p):return svc.dispatch('watch-start',{'name':p['name'],'revision':p['revision'],'depart_at':AT})
def poll(svc,w):return svc.dispatch('watch-refresh',{'id':w['id']})

class SavedTransferIntegration(unittest.TestCase):
    def test_saved_preference_and_explicit_access_round_trip(self):
        with saved_transfer_fixture() as (svc,f,c,calls,state):
            b=selected_payload(svc);self.assertFalse(svc.memory_db.exists())
            direct=save(svc,name='Direct',transfers=0)
            transfer=save(svc,name='Transfer')
            self.assertEqual(transfer['network'],'bus_only')
            self.assertEqual(transfer['bus_transfers'],1)
            self.assertEqual(transfer['access_points'],b['access_points'])
            for side in ('origin','destination'):
                self.assertEqual(transfer[side],b[side])
                self.assertNotEqual(transfer[side]['lat'],transfer['access_points'][side]['landmark']['lat'])
            memory=svc.memory_db.read_bytes()
            self.assertEqual({x['name']:x for x in svc.state()['point_commutes']},{direct['name']:direct,transfer['name']:transfer})
            self.assertEqual(check(svc,direct)['status'],'no_route')
            result=check(svc,transfer);self.assertEqual(result['status'],'ok',result)
            verify_journey(result['journeys'][0])
            self.assertEqual(calls,[]);self.assertEqual(svc.memory_db.read_bytes(),memory)
            self.assertEqual(svc.dispatch('point-history',{'name':transfer['name']})['history'],[])

    def test_tampered_choice_rejected_and_no_implicit_writes(self):
        with saved_transfer_fixture() as (svc,f,c,calls,state):
            p=selected_payload(svc)
            for variant in ('gap','anchor','coordinate','network','transfer'):
                b=copy.deepcopy(p)
                if variant=='gap':b['access_points']['origin']['gap_m']+=100
                elif variant=='anchor':b['access_points']['origin']['landmark']['name']='Private home'
                elif variant=='coordinate':b['origin']['lat']+=0.00001
                elif variant=='network':b['network']='bus_metro'
                else:b['bus_transfers']=2
                result=svc.dispatch('save-point-commute',b)
                self.assertEqual(result['status'],'invalid_request',(variant,result))
                self.assertFalse(svc.memory_db.exists())
            self.assertEqual(calls,[])

    def test_watch_cancellation_either_leg_and_stale_not_recovery(self):
        for cancellation in [('FIRST','route1','08:05:00'),('SECOND','route2','08:25:00')]:
            with self.subTest(cancellation=cancellation),saved_transfer_fixture() as (svc,f,c,calls,state):
                p=save(svc);memory=svc.memory_db.read_bytes()
                session=start(svc,p);self.assertEqual(session['status'],'ok',session)
                self.assertEqual(calls,[])
                w=session['watch'];a=poll(svc,w);self.assertEqual(a['status'],'ok',a)
                self.assertEqual(a['result']['decision']['recommended_index'],0)
                c.advance(60);state['cancel']=cancellation
                b=poll(svc,w);self.assertEqual(b['status'],'ok',b)
                self.assertIsNone(b['result']['decision']['recommended_index'])
                self.assertEqual(b['change']['kind'],'disruption_reported')
                c.advance(60)
                dup=poll(svc,w);self.assertIsNone(dup['change'])
                self.assertEqual(dup['watch']['events'],b['watch']['events'])
                c.advance(60);state['stale']=True
                stale=poll(svc,w);self.assertEqual(stale['change']['kind'],'evidence_lost')
                self.assertFalse(any(x['evidence']['status']=='provider_cancellation_reported' for x in stale['result']['candidate_evidence']))
                c.advance(60);state['stale']=False;state['cancel']=None
                recovered=poll(svc,w);self.assertEqual(recovered['change']['kind'],'evidence_recovered')
                self.assertIn('does not establish service restoration',recovered['change']['detail'])
                self.assertEqual(svc.memory_db.read_bytes(),memory)
                serialized=json.dumps(recovered['watch'])
                for private in ('Fixture West Hall','Fixture East Hall','PRIVATE-TRANSFER','FIRST','SECOND','latitude','longitude','trip_id'):
                    self.assertNotIn(private,serialized)
                self.assertEqual(svc.dispatch('point-history',{'name':p['name']})['history'],[])

    def test_explicit_remember_only_scoped_derived_summary(self):
        with saved_transfer_fixture() as (svc,f,c,calls,state):
            p=save(svc);memory=svc.memory_db.read_bytes()
            result=check(svc,p)
            self.assertEqual(result['status'],'ok',result)
            self.assertEqual(svc.memory_db.read_bytes(),memory)
            self.assertEqual(svc.dispatch('point-history',{'name':p['name']})['history'],[])
            remembered=check(svc,p,remember=True)
            self.assertEqual(remembered['status'],'ok',remembered)
            self.assertTrue(remembered['remember_result']['recorded'])
            h=svc.dispatch('point-history',{'name':p['name']})['history']
            self.assertEqual(len(h),1,h)
            serialized=json.dumps(h)
            for private in ('Fixture West Hall','Fixture East Hall','Mapped pedestrian point','access_points','landmark','FIRST','SECOND','trip_id','17.4','78.5'):
                self.assertNotIn(private,serialized)
            self.assertEqual(h[0]['summary']['network'],'bus_only')
            self.assertEqual(h[0]['summary']['bus_transfers'],1)
            again=check(svc,p,remember=True)
            self.assertFalse(again['remember_result']['recorded'])
            self.assertEqual(svc.dispatch('point-history',{'name':p['name']})['history'],h)
            self.assertEqual(calls,[])

    def test_saved_scope_revision_invalidates_watch(self):
        with saved_transfer_fixture() as (svc,f,c,calls,state):
            p=save(svc);w=start(svc,p)['watch']
            q=save(svc,transfers=0)
            self.assertNotEqual(p['revision'],q['revision'])
            self.assertNotEqual(poll(svc,w)['status'],'ok')
            self.assertNotEqual(start(svc,p)['status'],'ok')
            self.assertEqual(calls,[])

if __name__=='__main__':unittest.main()
