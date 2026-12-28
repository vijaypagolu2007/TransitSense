"""Board display validity: never infer service, late-only evidence or poll."""
import unittest
import test_v20_board_live_policy as policy
from test_v20_board_live_policy import fixture,response,Engine,NOW
from test_v20_board_qa import board_fixture,STOP,EPOCH
from transitsense.stop_board_live import annotate
from transitsense import evidence

class BoardExpiryTests(unittest.TestCase):
    def setUp(self):policy.BoardLiveTests.setUp(self)
    def check(self,row,complete=NOW):
        board,legs=fixture();out=annotate(board,legs,self.conn,Engine([row]),NOW,completion_clock=lambda:complete)
        self.assertEqual(board['departures'][0]['departure'],out['departures'][0]['departure'])
        return out
    def test_entity_floor_and_prediction_cap(self):
        for row,expected in [(response(),60),(response(minimum_evidence_timestamp=NOW-89),1),(response(board_prediction=NOW+8),8)]:
            with self.subTest(row=row):
                out=self.check(row);self.assertEqual(out['live_valid_for_seconds'],expected)
                self.assertEqual(out['departures'][0]['live_evidence']['status'],'provider_departure_estimate')
                self.assertNotIn('minimum_evidence_timestamp',str(out))
        out=self.check(response(minimum_evidence_timestamp=NOW-89),NOW+2)
        self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
        self.assertNotIn('departure_estimate',out['departures'][0]['live_evidence'])
    def test_missing_or_stale_entity_floor_never_promotes(self):
        for value in (None,True,NOW-91,NOW+31):
            out=self.check(response(minimum_evidence_timestamp=value))
            self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
            self.assertNotIn('departure_estimate',out['departures'][0]['live_evidence'])
        out=self.check(response(),NOW-1)
        self.assertEqual(out['live_valid_for_seconds'],0)
        self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
    def test_fixed_source_reason_and_unknown_exact_match(self):
        for status,expected in [('stale_or_future','stale_or_future'),('malformed_source','malformed'),('unknown_source','unavailable')]:
            a=response();a['source_details']['trip_updates']['status']=status
            out=self.check(a);self.assertEqual(out['live_source_state'],expected)
            self.assertEqual(out['departures'][0]['live_evidence']['status'],'unknown')
        unknown=self.check(response('route_observed'));self.assertEqual(unknown['live_source_state'],'fresh_pair')
        self.assertEqual(unknown['departures'][0]['live_evidence']['status'],'unknown')
    def test_actual_entrypoint_expiry_validity_and_source_quality(self):
        for scenario,expected in [('fresh','fresh_pair'),('stale','stale_or_future'),('malformed','malformed')]:
            with self.subTest(scenario=scenario),board_fixture() as (svc,up,calls):
                if scenario=='stale':up[evidence.UPDATES]['header']['timestamp']=EPOCH-900
                if scenario=='malformed':up[evidence.UPDATES]['header']={}
                static=svc.dispatch('stop-board',{'stop_id':STOP});self.assertFalse(calls)
                live=svc.dispatch('stop-board',{'stop_id':STOP,'live':True})
                self.assertEqual(live['live_source_state'],expected)
                self.assertEqual(live['live_valid_for_seconds'],60)
                self.assertEqual([r['departure'] for r in static['departures']],[r['departure'] for r in live['departures']])
                self.assertEqual(len(calls),2);self.assertFalse(svc.memory_db.exists())
                if scenario!='fresh':self.assertTrue(all(r['live_evidence']['status'] in ('unknown','not_checked') for r in live['departures']))

if __name__=='__main__':unittest.main()
