from datetime import datetime, timedelta
import unittest
from unittest.mock import patch
from transitsense import departure_advisor as advisor
from transitsense.routing import IST


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        self.base=datetime(2026,12,25,23,45,tzinfo=IST)
        self.by=self.base+timedelta(minutes=60)
        self.profile={'network':'bus_only','bus_transfers':1,'revision':'fake-revision','origin':{'lat':17.4,'lon':78.45},'destination':{'lat':17.42,'lon':78.46}}
        self.calls=[]; self.now=0; self.current=True; self.scope=('a'*64,'v','b'*64)
        def summarize(result,depart,deadline,transfers):
            if result is None: return {'status':'unknown','search_partial':True,'reason':'Unavailable.'},None
            return {'status':'fits_schedule','search_partial':False,'arrival_latest':(depart+timedelta(minutes=10)).isoformat(),
                    'buffer_seconds':int((deadline-depart-timedelta(minutes=10)).total_seconds()),'transfers':0,
                    'route_numbers':['280'],'reason':'Sampled fit.'},result['scope']
        p=patch.object(advisor,'summarize',side_effect=summarize);p.start();self.addCleanup(p.stop)
    def plan(self,depart,deadline):
        self.calls.append((depart,deadline));return {'network':'bus_only','bus_transfers':1,'depart_at':depart.isoformat(),'arrive_by':deadline.isoformat(),'live_requested':False,'scope':self.scope,'origin':self.profile['origin'],'destination':self.profile['destination']}
    def run_compare(self,plan=None,by=None):
        return advisor.compare(self.profile,self.base,by or self.by,plan or self.plan,lambda:self.current,monotonic=lambda:self.now)
    def test_fixed_deadline_and_overnight(self):
        out=self.run_compare()
        self.assertEqual(out['status'],'ok');self.assertEqual(out['latest_sampled_fit_index'],2)
        self.assertEqual([s['offset_minutes'] for s in out['slots']],[0,15,30])
        self.assertEqual([t[0] for t in self.calls],[self.base+timedelta(minutes=i) for i in (0,15,30)])
        self.assertTrue(all(t[1]==self.by for t in self.calls));self.assertFalse(out['coverage_partial'])
        self.assertEqual(out['slots'][1]['depart_at'],'2026-12-26T00:00:00+05:30')
    def test_deadline_and_budget_bound(self):
        out=self.run_compare(by=self.base+timedelta(minutes=15))
        self.assertEqual(len(self.calls),1);self.assertEqual([s['status'] for s in out['slots']],['fits_schedule','not_checked_after_deadline','not_checked_after_deadline'])
        self.assertFalse(out['coverage_partial']);self.calls.clear()
        def slow(d,b):
            out=self.plan(d,b);self.now+=25;return out
        out=self.run_compare(plan=slow)
        self.assertEqual(len(self.calls),1);self.assertEqual([s['status'] for s in out['slots']],['fits_schedule','not_checked_budget','not_checked_budget'])
        self.assertEqual(out['latest_sampled_fit_index'],0);self.assertTrue(out['coverage_partial'])
    def test_revision_change_aborts_before_later_call(self):
        def edited(d,b):
            result=self.plan(d,b); self.current=False;return result
        out=self.run_compare(plan=edited)
        self.assertEqual(len(self.calls),1);self.assertEqual(out['status'],'scope_changed');self.assertEqual(out['slots'],[]);self.assertIsNone(out['latest_sampled_fit_index'])
    def test_source_change_discards_prior_fit(self):
        def changed(d,b):
            result=self.plan(d,b)
            if len(self.calls)==2:result['scope']=('c'*64,'v','b'*64)
            return result
        out=self.run_compare(plan=changed)
        self.assertEqual(len(self.calls),2);self.assertEqual(out['status'],'scope_changed');self.assertIsNone(out['latest_sampled_fit_index']);self.assertEqual(out['slots'],[])
    def test_unavailable_slot_unknown_and_forbidden_live_abort(self):
        def failed(d,b):
            self.calls.append((d,b));raise RuntimeError('private detail never shown')
        result=self.run_compare(plan=failed)
        self.assertEqual(len(self.calls),3);self.assertTrue(all(s['status']=='unknown' for s in result['slots']));self.assertNotIn('private detail',str(result));self.assertIsNone(result['latest_sampled_fit_index'])
        self.calls.clear()
        def live(d,b):return {**self.plan(d,b),'live_requested':True}
        result=self.run_compare(plan=live);self.assertEqual(len(self.calls),1);self.assertEqual(result['status'],'scope_changed')

if __name__=='__main__':unittest.main()
