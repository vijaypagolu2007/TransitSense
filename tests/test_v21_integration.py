"""Independent v2.1 deadline advisor on fictional GTFS/pedestrian graph."""
from contextlib import contextmanager
from unittest.mock import patch
import unittest,json
import test_v11_walk_multimodal as v11
from test_v12_point_qa import NOW,AT
from transitsense.console import ConsoleService
from transitsense import gtfs

@contextmanager
def advisor_fixture():
    f=v11.MixedTemporalQATests();f.setUp();f.bus.close()
    (f.root/'bus.sqlite3').unlink()
    bus=v11.transit_fixture_archive(f.root,'bus',[('B0',v11.point(1,0)),('B2',v11.point(41,0))],
      [('PRIVATE-EARLY','B2',0),('PRIVATE-MIDDLE','B2',0),('PRIVATE-LATE','B2',0)],
      [('PRIVATE-EARLY','B0',1,'08:05:00'),('PRIVATE-EARLY','B2',2,'08:25:00'),
       ('PRIVATE-MIDDLE','B0',1,'08:20:00'),('PRIVATE-MIDDLE','B2',2,'08:40:00'),
       ('PRIVATE-LATE','B0',1,'08:35:00'),('PRIVATE-LATE','B2',2,'09:05:00')])
    gtfs.build_index('bus',f.root/'bus.sqlite3',bus)
    calls=[]
    def deny(*a,**k):calls.append('forbidden');raise AssertionError('No provider/model authorized')
    svc=ConsoleService(f.root,f.root/'advisor-memory.sqlite3',walk_dir=f.root/'walk',shape_dir=f.root/'missing-shapes',clock=lambda:NOW,model_factory=deny,live_factory=deny)
    try:
        with patch('transitsense.console.get_json',side_effect=deny):yield svc,f,calls
    finally:f.doCleanups()

def save_profile(svc,f,name='Fixture deadline',deadline='08:50',network='bus_only'):
    body={'name':name,'origin':{**f.origin,'name':'Fixture origin'},'destination':{**f.destination,'name':'Fixture destination'},'depart_time':'08:00','arrive_by':deadline}
    if network=='bus_only':body.update(network='bus_only',bus_transfers=0,access_points={})
    r=svc.dispatch('save-point-commute',body)
    assert r['status']=='ok',r
    return r['commute']

def advisor(svc,p,depart=AT,**extra):
    return svc.dispatch('departure-advisor',{'name':p['name'],'revision':p['revision'],'depart_at':depart,**extra})

class AdvisorIntegration(unittest.TestCase):
    def test_real_fixture_three_fixed_deadline_samples_safe(self):
        with advisor_fixture() as (svc,f,calls):
            p=save_profile(svc,f);memory=svc.memory_db.read_bytes()
            # This endpoint should never even read remembered decisions.
            with patch('transitsense.point_commutes.history_point_observations',side_effect=AssertionError('Unexpected history read')):
                r=advisor(svc,p)
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual(r['arrive_by'],'2026-12-25T08:50:00+05:30')
            self.assertEqual(r['latest_sampled_fit_index'],1)
            self.assertEqual([x['offset_minutes'] for x in r['slots']],[0,15,30])
            self.assertEqual([x['status'] for x in r['slots']],['fits_schedule','fits_schedule','estimated_late'])
            self.assertFalse(r['coverage_partial'])
            for slot in r['slots']:
                self.assertIn('arrival_latest',slot)
                self.assertIs(type(slot['buffer_seconds']),int)
            self.assertEqual(calls,[])
            self.assertEqual(svc.memory_db.read_bytes(),memory)
            self.assertEqual(svc.dispatch('point-history',{'name':p['name']})['history'],[])
            serial=json.dumps(r)
            for private in ('PRIVATE-','trip_id','route_id','Fixture origin','Fixture destination','17.4','78.5'):
                self.assertNotIn(private,serial)

    def test_unsupported_scope_and_stale_revision_no_planner(self):
        with advisor_fixture() as (svc,f,calls):
            p=save_profile(svc,f)
            updated=save_profile(svc,f,deadline='08:40')
            legacy=save_profile(svc,f,name='Legacy',network='mixed')
            memory=svc.memory_db.read_bytes()
            with patch.object(svc,'_multimodal',side_effect=AssertionError('Planner not authorized')):
                for stale in (p,legacy):self.assertEqual(advisor(svc,stale)['status'],'invalid_request')
                for extra in ({'live':True},{'remember':True},{'arrive_by':'09:00'},{'offsets':[0,60]}):self.assertEqual(advisor(svc,updated,**extra)['status'],'invalid_request')
            self.assertEqual(calls,[])
            self.assertEqual(svc.memory_db.read_bytes(),memory)

    def test_partial_no_option_never_promoted_to_no_service(self):
        with advisor_fixture() as (svc,f,calls):
            p=save_profile(svc,f,deadline='09:30')
            original=svc._multimodal
            def partial(args,**kw):
                result=original(args,**kw)
                result['coverage']['search_truncated']=True
                return result
            with patch.object(svc,'_multimodal',side_effect=partial):
                r=advisor(svc,p,depart='2026-12-25T08:45+05:30')
            self.assertEqual(r['status'],'ok',r)
            self.assertTrue(r['coverage_partial'])
            self.assertIsNone(r['latest_sampled_fit_index'])
            self.assertEqual([x['status'] for x in r['slots']],['partial_no_option']*3)
            self.assertEqual(calls,[])

    def test_revision_edit_mid_comparison_discards_prior_fit(self):
        with advisor_fixture() as (svc,f,calls):
            p=save_profile(svc,f)
            original=svc._multimodal;count=0
            def edit(args,**kw):
                nonlocal count
                count+=1
                result=original(args,**kw)
                save_profile(svc,f,deadline='08:45')
                return result
            with patch.object(svc,'_multimodal',side_effect=edit):
                r=advisor(svc,p)
            self.assertEqual(r['status'],'scope_changed',r)
            self.assertEqual(r['slots'],[])
            self.assertIsNone(r['latest_sampled_fit_index'])
            self.assertEqual(count,1)
            self.assertEqual(calls,[])

    def test_after_deadline_slots_not_checked(self):
        with advisor_fixture() as (svc,f,calls):
            p=save_profile(svc,f,deadline='08:20')
            original=svc._multimodal
            queried=[]
            def wrap(args,**kw):
                queried.append(dict(args));return original(args,**kw)
            with patch.object(svc,'_multimodal',side_effect=wrap):
                r=advisor(svc,p)
            self.assertEqual(r['status'],'ok',r)
            self.assertEqual([x['status'] for x in r['slots']],['estimated_late','estimated_late','not_checked_after_deadline'])
            self.assertEqual(len(queried),2)
            self.assertEqual({x['arrive_by'] for x in queried},{'2026-12-25T08:20:00+05:30'})
            self.assertEqual(calls,[])

if __name__=='__main__':unittest.main()
