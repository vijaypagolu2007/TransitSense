"""Pure automatic decision regression against v30's actual static fixture."""
import copy
import json
import unittest
from datetime import timedelta
from transitsense import auto_transfer_decisions as decision, point_decisions, walking
import test_v30_auto_policy as fixture


class AutoDecisionTests(unittest.TestCase):
    setUp_fixture=fixture.AutomaticTransferPolicyTests.setUp
    trip=fixture.AutomaticTransferPolicyTests.trip
    ask=fixture.AutomaticTransferPolicyTests.ask

    def setUp(self):
        self.setUp_fixture()
        self.trip('DIRECT','R3',[('O',fixture.sec(14,5)),('D',fixture.sec(15,10))])
        self.plan=self.ask(deadline=fixture.AT+timedelta(minutes=90))
        self.plan['walk_graph_sha256']=walking.SOURCE_SHA256
        self.now=int(fixture.AT.timestamp())
        self.assertEqual(self.plan['status'],'ok')
        self.assertEqual([j['transfers'] for j in self.plan['journeys']],[1,0])

    def wrap(self,i,k,status,stamp=None):
        leg=self.plan['journeys'][i]['legs'][k]
        source={'status':'fresh','timestamp':self.now if stamp is None else stamp,'version_matches':True,'feed_version':'fixture-v30'}
        row={'route_id':leg['route_id'],'leg_index':0,'status':status,'matched_buses':2}
        if status=='provider_stop_skipped_reported':row['board_status']='skipped'
        if status=='leg_prediction_available':row.update(board_prediction=self.now+600,alight_prediction=self.now+1200)
        return {'candidate_index':i,'leg_index':k,'mode':'bus','route_id':leg['route_id'],'static_leg_key':point_decisions.static_leg_key(leg),
                'evidence':{'status':status,'mode':'bus','static_feed_version':'fixture-v30','static_sha256':'a'*64,'checked_at':self.now,
                            'source_details':{'vehicle_positions':source.copy(),'trip_updates':source.copy()},'legs':[row]}}

    def assess(self,wrappers=(),live=True):
        return decision.assess(self.plan,list(wrappers),self.now,live)

    def test_no_live_ignores_disruption_and_opaque_summary(self):
        d=self.assess([self.wrap(0,0,'provider_cancellation_reported')],False)
        self.assertEqual(d['state'],'schedule_only')
        self.assertEqual(d['recommended_index'],0)
        s=decision.summary(self.plan,d,self.now)
        self.assertIsNotNone(s);self.assertEqual(s['candidate_count'],2)
        self.assertEqual(s['checked_legs'],0);self.assertEqual(s['unknown_legs'],3)
        self.assertEqual(s['recommendation_key'],d['candidate_assessments'][0]['fingerprint'])
        self.assertNotIn('DIRECT',json.dumps(s));self.assertNotIn('route_id',json.dumps(d))
        self.assertNotIn('trip_id',json.dumps(d));self.assertNotIn('board_prediction',json.dumps(d))
        self.assertNotIn('path',json.dumps(d))

    def test_fresh_cancel_or_skip_chooses_unknown_direct_alternative(self):
        for status in ('provider_cancellation_reported','provider_stop_skipped_reported'):
            with self.subTest(status=status):
                d=self.assess([self.wrap(0,1,status)])
                self.assertEqual(d['state'],'alternative_recommended')
                self.assertEqual(d['recommended_index'],1)
                self.assertEqual(d['schedule_best_index'],0)
                self.assertTrue(d['candidate_assessments'][0]['disrupted'])
                s=decision.summary(self.plan,d,self.now)
                self.assertEqual(s['disrupted_candidates'],1)
                self.assertEqual(len(s['disrupted_candidate_keys']),1)
                self.assertEqual(s['source_timestamps'],{'vehicle_positions':self.now,'trip_updates':self.now})

    def test_stale_duplicate_and_wrong_leg_key_never_disrupt(self):
        wrong=self.wrap(0,1,'provider_cancellation_reported')
        wrong['static_leg_key']=point_decisions.static_leg_key(self.plan['journeys'][0]['legs'][0])
        for rows in ([self.wrap(0,1,'provider_cancellation_reported',self.now-91)],[wrong],
                     [self.wrap(0,1,'provider_cancellation_reported'),self.wrap(0,1,'route_observed')]):
            d=self.assess(rows)
            self.assertEqual(d['recommended_index'],0)
            self.assertFalse(d['candidate_assessments'][0]['disrupted'])

    def test_all_fit_disrupted_and_no_arrival_prediction_output(self):
        d=self.assess([self.wrap(0,0,'provider_cancellation_reported'),self.wrap(1,0,'provider_stop_skipped_reported')])
        self.assertEqual(d['state'],'confirmed_disruption_no_feasible_alternative')
        self.assertIsNone(d['recommended_index'])
        p=self.assess([self.wrap(0,0,'leg_prediction_available')])
        self.assertEqual(p['state'],'provider_trip_evidence')
        self.assertNotIn('board_prediction',json.dumps(p))
        self.assertNotIn('alight_prediction',json.dumps(p))

    def test_malformed_walk_or_source_clears_scope_and_memory(self):
        for mutate in (lambda p:p['journeys'][0]['transfer'].__setitem__('actual_wait_seconds',1),
                       lambda p:p['journeys'][0]['walks'][0]['evidence'].__setitem__('sha256','b'*64),
                       lambda p:p['journeys'][0]['legs'][1].__setitem__('from_stop_id','A'),
                       lambda p:p['journeys'][1].__setitem__('evidence',{**p['journeys'][1]['evidence'],'sha256':'b'*64})):
            bad=copy.deepcopy(self.plan);mutate(bad)
            d=decision.assess(bad,[],self.now,True)
            self.assertEqual(d['state'],'invalid_static_scope')
            self.assertIsNone(d['recommended_index'])
            self.assertIsNone(decision.summary(bad,d,self.now))

    def test_direct_only_nullable_graph_and_summary_malformed(self):
        plan=copy.deepcopy(self.plan);plan['journeys']=[plan['journeys'][1]];plan['walk_graph_sha256']=None
        d=decision.assess(plan,[],self.now,False)
        self.assertEqual(d['recommended_index'],0)
        s=decision.summary(plan,d,self.now)
        self.assertIsNone(s['graph_sha256'])
        d['candidate_assessments'][0]['transfers']=False
        self.assertIsNone(decision.summary(plan,d,self.now))

if __name__=='__main__':unittest.main()
