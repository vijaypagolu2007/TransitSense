"""Controlled automatic schedule comparisons against real planner fixture."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from scripts.evaluate_auto_decision import fixture as synthetic_fixture, FIX_IDS, BASE
from transitsense.console import ConsoleService
from datetime import timedelta
from transitsense import auto_departure_advisor as advisor, walking
import test_v30_auto_policy as fixture
from test_v30_auto_policy import AT, sec


class AutoDepartureTests(unittest.TestCase):
    trip = fixture.AutomaticTransferPolicyTests.trip

    def setUp(self):
        fixture.AutomaticTransferPolicyTests.setUp(self)
        self.trip('DIRECT','R3',[('O',sec(14,35)),('D',sec(15,10))])
        self.profile={'name':'Private example','revision':'1'*32,'origin_id':'O',
                      'destination_id':'D','depart_time':'14:00','arrive_by':'15:15'}
        self.deadline=AT+timedelta(minutes=75)
        self.calls=[]
        self.guard=True

    def plan(self, depart, deadline):
        self.calls.append((depart,deadline))
        from transitsense.auto_walking_transfer import plan
        result=plan(self.conn,self.graph,'O','D',depart,deadline)
        result['walk_graph_sha256']=walking.SOURCE_SHA256
        result['live_requested']=False
        return result

    def compare(self, planner=None, base=AT, deadline=None, **kw):
        return advisor.compare(self.profile,base,deadline or self.deadline,planner or self.plan,lambda:self.guard,**kw)

    def test_actual_samples_exact_absolute_deadline(self):
        result=self.compare()
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual([r['status'] for r in result['slots']],['fits_schedule']*3,result)
        self.assertEqual(result['latest_sampled_fit_index'],2)
        self.assertEqual([r['buffer_seconds'] for r in result['slots']],[25*60,5*60,5*60])
        self.assertEqual([r['transfers'] for r in result['slots']],[1,0,0])
        self.assertEqual(self.calls,[(AT+timedelta(minutes=n),self.deadline) for n in (0,15,30)])
        self.assertEqual(len({r['scope_key'] for r in result['slots']}),3)
        encoded=json.dumps(result)
        for value in ('Private example','DIRECT','trip_id','route_id','origin_id','destination_id','"path"','"lat"','"lon"'):
            self.assertNotIn(value,encoded)
        self.assertEqual(len(result['slots'][0]['candidate_fingerprint']),64)

    def test_fixed_midnight_deadline_unchanged_and_after_deadline_not_checked(self):
        base=AT.replace(hour=23,minute=50)
        deadline=(base+timedelta(minutes=20))
        self.profile['arrive_by']='00:10'
        result=self.compare(base=base,deadline=deadline)
        self.assertEqual(self.calls,[(base,deadline),(base+timedelta(minutes=15),deadline)])
        self.assertEqual(result['slots'][2]['status'],'not_checked_after_deadline')
        self.assertEqual(result['arrive_by'],deadline.isoformat())
        self.assertIsNone(result['latest_sampled_fit_index'])

    def test_budget_soft_and_failed_planner_unknown(self):
        ticks=iter([0,0,26,26]);result=self.compare(monotonic=lambda:next(ticks))
        self.assertEqual(len(self.calls),1)
        self.assertTrue(result['coverage_partial'])
        self.assertEqual([r['status'] for r in result['slots']][1:],['not_checked_budget']*2)
        bad=self.compare(planner=lambda *_:None)
        self.assertEqual([r['status'] for r in bad['slots']],['unknown']*3)
        self.assertIsNone(bad['latest_sampled_fit_index'])

    def test_changed_profile_or_guard_discards_prior_results(self):
        def plan(d,b):
            result=self.plan(d,b)
            if len(self.calls)==2:self.guard=False
            return result
        result=self.compare(planner=plan)
        self.assertEqual(result['status'],'scope_changed');self.assertEqual(result['slots'],[])
        self.assertIsNone(result['latest_sampled_fit_index']);self.assertEqual(len(self.calls),2)
        self.calls.clear(); self.assertEqual(self.compare()['status'],'scope_changed');self.assertFalse(self.calls)

    def test_scope_changes_and_live_rejected(self):
        for field,value in [('depart_at',AT.isoformat()),('arrive_by',(self.deadline+timedelta(days=1)).isoformat()),('live_requested',True)]:
            with self.subTest(field=field):
                self.calls.clear()
                def plan(d,b):
                    result=self.plan(d,b)
                    if len(self.calls)==2: result[field]=value
                    return result
                result=self.compare(planner=plan)
                self.assertEqual(result['status'],'scope_changed');self.assertEqual(result['slots'],[])
        self.calls.clear()
        def changed_graph(d,b):
            result=self.plan(d,b)
            if len(self.calls)==2: result['walk_graph_sha256']='b'*64
            return result
        self.assertEqual(self.compare(planner=changed_graph)['status'],'scope_changed')

    def test_ignores_untrusted_selection_and_live_decision(self):
        def plan(d,b):
            result=self.plan(d,b); result.update(selected=99,recommended_index=99,decision={'state':'route_observed'})
            return result
        out=self.compare(planner=plan)
        self.assertEqual(out['slots'][0]['candidate_index'],0)
        self.assertNotIn('decision',out)

    def test_late_partial_and_invalid_profile(self):
        self.profile['arrive_by']='14:25'
        out=self.compare(deadline=AT+timedelta(minutes=25))
        self.assertIsNone(out['latest_sampled_fit_index'])
        self.assertTrue(all(x['status'] in ('estimated_late','partial_no_option','no_supported_option','not_checked_after_deadline') for x in out['slots']),out)
        self.profile['arrive_by']='15:15'; self.graph.available=False
        out=self.compare();self.assertTrue(out['coverage_partial']);self.assertEqual(out['latest_sampled_fit_index'],2)
        self.profile['arrive_by']=None
        with self.assertRaises(ValueError):self.compare()


class AutoDepartureBoundaryTests(unittest.TestCase):
    def test_full_dispatch_planner_real_local_fixture_no_external_or_memory(self):
        # Existing archive fixture has real indexed dated legs and directed graph,
        # not the mocked walking proof used by the focused policy cases above.
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'source'; synthetic_fixture(path)
            memory=Path(tmp)/'absent.sqlite3'; forbidden=[]
            def deny(*a,**kw):
                forbidden.append(True); raise AssertionError('No external/provider/model')
            service=ConsoleService(path,memory,walk_dir=path/'walk',model_factory=deny,live_factory=deny)
            deadline=BASE+timedelta(hours=2)
            profile={'name':'Private fixture','revision':'a'*32,'origin_id':FIX_IDS[0],
                     'destination_id':FIX_IDS[-1],'depart_time':BASE.strftime('%H:%M'),
                     'arrive_by':deadline.strftime('%H:%M')}
            calls=[]
            def planner(depart, by):
                calls.append((depart,by))
                return service._auto_decision_check({'origin_id':profile['origin_id'],
                    'destination_id':profile['destination_id'],'depart_at':depart.isoformat(),
                    'arrive_by':by.isoformat()},False,scope_guard=lambda:True)
            with patch('socket.socket.connect',side_effect=deny):
                result=advisor.compare(profile,BASE,deadline,planner,lambda:True)
            self.assertEqual(result['status'],'ok',result)
            self.assertEqual(result['slots'][0]['status'],'fits_schedule',result)
            self.assertEqual(result['slots'][0]['transfers'],1)
            self.assertEqual(len(calls),3)
            self.assertTrue(all(by==deadline for _,by in calls))
            self.assertFalse(forbidden); self.assertFalse(memory.exists())
            self.assertNotIn('PRIVATE-',json.dumps(result))


if __name__=='__main__': unittest.main()
