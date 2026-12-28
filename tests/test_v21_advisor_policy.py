import json,unittest
from transitsense.departure_advisor_policy import summarize
from test_same_stop_bus_policy import fixture,stamp

def plan(transfers=0):
    p=fixture();j=p['journeys'][0];p.update(status='ok',live_requested=False,bus_transfers=transfers);p['coverage']['max_bus_transfers']=transfers
    p['journeys']=[j];p['origin']=j['walks'][0]['from'].copy();p['destination']=j['walks'][1]['to'].copy()
    for n,l in enumerate(j['legs']):l['route_number']=['280','218C'][n]
    for w in j['walks']:w['distance_m']=160
    if transfers==0:
        j['legs']=[j['legs'][0]];j['legs'][0].update(to_stop_id='B',arrival=stamp('14:40'))
        j.update(transfers=0,route_validity='static_network_and_mapped_walk_supported');j.pop('transfer')
    return p

def one(p):return summarize(p,p['depart_at'],p['arrive_by'],p['bus_transfers'])
class AdvisorPolicyTests(unittest.TestCase):
    def test_direct_or_transfer_fit_and_margin(self):
        for n in (0,1):
            p=plan(n);s,scope=one(p);self.assertEqual(s['status'],'fits_schedule');self.assertEqual(s['buffer_seconds'],1800);self.assertEqual(s['arrival_latest'],stamp('14:45'));self.assertEqual(s['transfers'],n);self.assertEqual(s['route_numbers'],['280','218C'][:n+1]);self.assertIsNotNone(scope);self.assertNotIn('trip-',json.dumps(s));self.assertNotIn('17.4',json.dumps(s))
    def test_late_and_partial(self):
        p=plan();p['arrive_by']=stamp('14:44');p['coverage']['search_truncated']=True
        s,scope=one(p);self.assertEqual(s['status'],'estimated_late');self.assertEqual(s['buffer_seconds'],-60);self.assertTrue(s['search_partial']);self.assertIsNotNone(scope)
        p['arrive_by']=stamp('14:45');s,_=one(p);self.assertEqual(s['status'],'fits_schedule');self.assertEqual(s['buffer_seconds'],0);self.assertTrue(s['search_partial'])
    def test_empty_and_unsupported_distinct(self):
        p=plan();p.update(status='no_route',journeys=[]);s,scope=one(p);self.assertEqual(s['status'],'no_supported_option');self.assertIsNotNone(scope)
        p['coverage']['search_truncated']=True;s,_=one(p);self.assertEqual(s['status'],'partial_no_option');self.assertIsNone(s['buffer_seconds'])
        p['status']='unsupported';s,scope=one(p);self.assertEqual(s['status'],'unknown');self.assertIsNotNone(scope)
    def test_scope_and_evidence_corruption(self):
        for mutate in (lambda p:p.update(live_requested=True),lambda p:p.update(bus_transfers=True),lambda p:p['coverage'].update(max_bus_transfers=True),lambda p:p['coverage'].update(search_truncated=1),lambda p:p.update(walk_graph_sha256='bad'),lambda p:p['evidence']['bus'].update(sha256='bad'),lambda p:p['journeys'][0]['evidence']['bus'].update(sha256='f'*64),lambda p:p['journeys'][0]['walks'][0]['evidence'].update(sha256='e'*64),lambda p:p['journeys'][0].update(arrival=stamp('14:46'),arrival_window=[stamp('14:46')]*2),lambda p:p.update(candidate_evidence=[{'status':'route_observed'}]),lambda p:p['origin'].update(lat=17.43)):
            p=plan();mutate(p);s,scope=one(p);self.assertEqual(s['status'],'unknown');self.assertIsNone(s['arrival_latest'])
        p=plan();s,scope=summarize(p,stamp('14:01'),p['arrive_by'],0);self.assertEqual(s['status'],'unknown');self.assertIsNone(scope)
        s,scope=summarize(p,p['depart_at'],stamp('15:16'),0);self.assertEqual(s['status'],'unknown');self.assertIsNone(scope)
    def test_same_stop_transfer_corruption(self):
        p=plan(1);p['journeys'][0]['transfer']['to_stop_id']='NEARBY';s,_=one(p);self.assertEqual(s['status'],'unknown')
    def test_serialized_decision_not_trusted_and_public_label_safe(self):
        p=plan();p['decision']={'state':'deadline_estimated_missed','recommended_index':999};p['journeys'][0]['legs'][0]['route_number']='PRIVATE\x00BAD';s,_=one(p)
        self.assertEqual(s['status'],'fits_schedule');self.assertEqual(s['route_numbers'],[]);self.assertNotIn('PRIVATE',json.dumps(s))
if __name__=='__main__':unittest.main()
