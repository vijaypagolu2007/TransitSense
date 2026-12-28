"""Focused automatic-stop search policies on actual in-memory GTFS tables."""
import copy,sqlite3,unittest
from datetime import datetime,timedelta
from unittest.mock import Mock,patch
from transitsense import gtfs,routing,walking
from transitsense import auto_walking_transfer as auto
from test_v22_walk_policy import fixture

AT=datetime(2026,12,25,14,tzinfo=routing.IST)

def sec(h,m):return h*3600+m*60

class AutomaticTransferPolicyTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:');self.addCleanup(self.conn.close)
        self.conn.executescript(gtfs.SCHEMA);self.conn.executescript(gtfs.INDEXES)
        self.conn.executemany('INSERT INTO metadata VALUES (?,?)', [('mode','bus'),('feed_version','fixture-v30'),('sha256','a'*64),('source','fixture')])
        raw,p,s=fixture();self.raw=raw
        self.conn.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)',[
            ('O','Origin',17.39,78.5,None,0),('A','Alight',p['lat'],p['lon'],None,0),
            ('B','Board',s['lat'],s['lon'],None,0),('D','Destination',17.42,78.5,None,0)])
        self.conn.executemany('INSERT INTO routes VALUES (?,?,?)',[('R1','280','First'),('R2','113','Second'),('R3','10','Direct')])
        self.conn.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
        self.trip('F','R1',[('O',sec(14,5)),('A',sec(14,15))])
        self.trip('SHORT','R2',[('B',sec(14,19)),('D',sec(14,40))])
        self.trip('L','R2',[('B',sec(14,30)),('D',sec(14,50))])
        self.graph=Mock();self.graph.available=True;self.graph.source_digest.return_value=walking.SOURCE_SHA256
        def route(origin,destination,**kwargs):
            return copy.deepcopy(self.raw) if origin.get('stop_id')=='A' and destination.get('stop_id')=='B' else None
        self.graph.route.side_effect=route
        self.proof=self.enterContext(patch.object(auto,'verify_directed_path',return_value=True))

    def trip(self,tid,route,stops):
        self.conn.execute('INSERT INTO trips VALUES (?,?,?,?,?)',(tid,route,'S','Destination',0))
        self.conn.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',[(tid,i,s,t,t,1,0,0) for i,(s,t) in enumerate(stops,1)])

    def ask(self,depart=AT,deadline=None):return auto.plan(self.conn,self.graph,'O','D',depart,deadline)

    def changes(self,r):return [j for j in r.get('journeys',[]) if j.get('transfers')==1]

    def assert_change(self,r):
        self.assertEqual(r['status'],'ok',r);rows=self.changes(r);self.assertTrue(rows,r)
        j=rows[0];self.assertEqual([l['trip_id'] for l in j['legs']],['F','L'])
        self.assertEqual([(l['from_stop_id'],l['to_stop_id']) for l in j['legs']],[('O','A'),('B','D')])
        t=j['transfer'];self.assertGreaterEqual(t['actual_wait_seconds'],300)
        self.assertEqual(t['actual_connection_seconds'],900)
        self.assertEqual(t['actual_wait_seconds'],900-t['mapped_walk_seconds']-t['assumed_gap_seconds'])
        self.assertLessEqual(r['coverage']['graph_checks'],6);self.assertLessEqual(r['coverage']['planning_calls'],1)
        return j

    def test_automatically_finds_feasible_change_not_short(self):
        self.assert_change(self.ask());self.proof.assert_called()
        self.assertTrue(all(x.kwargs['max_distance_m']==600 and x.kwargs['max_snap_m']==30 for x in self.graph.route.call_args_list))

    def test_previous_service_day_exact_overnight(self):
        self.conn.execute('UPDATE stop_times SET arrival=arrival+86400,departure=departure+86400')
        j=self.assert_change(self.ask(AT+timedelta(days=1)))
        self.assertEqual([x['service_date'] for x in j['legs']],['2026-12-25','2026-12-25'])
        self.assertEqual(datetime.fromisoformat(j['legs'][0]['departure']).date(),(AT+timedelta(days=1)).date())

    def test_denied_parent_or_stricter_min(self):
        self.conn.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)',[('P','Parent A',17.4,78.5,None,1),('Q','Parent B',17.4,78.5012,None,1)])
        self.conn.execute("UPDATE stops SET parent_station='P' WHERE stop_id='A'")
        self.conn.execute("UPDATE stops SET parent_station='Q' WHERE stop_id='B'")
        self.conn.execute("INSERT INTO transfers VALUES ('P','Q',3,NULL)")
        self.conn.execute("INSERT INTO transfers VALUES ('A','B',2,100)")
        self.assertFalse(self.changes(self.ask()))
        self.conn.execute('DELETE FROM transfers');self.conn.execute("INSERT INTO transfers VALUES ('P','Q',2,901)")
        self.assertFalse(self.changes(self.ask()))

    def test_frequency_candidate_cannot_be_promoted(self):
        self.conn.execute("INSERT INTO frequencies VALUES ('F',50700,51000,600,1)")
        self.assertFalse(self.changes(self.ask()))

    def test_same_trip_not_converted_to_walk(self):
        self.conn.execute('DELETE FROM stop_times');self.conn.execute('DELETE FROM trips')
        self.trip('THROUGH','R3',[('O',sec(14,5)),('A',sec(14,15)),('B',sec(14,30)),('D',sec(14,50))])
        r=self.ask();self.assertEqual(r['status'],'ok',r);self.assertFalse(self.changes(r))
        self.assertTrue(any(j.get('transfers')==0 for j in r['journeys']))

    def test_direct_baseline_survives_missing_graph_as_partial(self):
        self.trip('DIRECT','R3',[('O',sec(14,5)),('D',sec(15,10))]);self.graph.available=False
        r=self.ask();self.assertEqual(r['status'],'ok',r);self.assertFalse(self.changes(r));self.assertTrue(r['coverage']['search_truncated'])
        self.graph.route.assert_not_called()

    def test_directed_verifier_failure_and_source_change(self):
        self.proof.return_value=False;self.assertFalse(self.changes(self.ask()))
        self.proof.return_value=True
        def change(*args,**kwargs):
            self.graph.source_digest.return_value='b'*64
            return copy.deepcopy(self.raw)
        self.graph.route.side_effect=change
        r=self.ask();self.assertFalse(self.changes(r))

    def test_explicit_work_caps_are_partial_not_complete_absence(self):
        for constant in ('MAX_GRAPH_CHECKS','MAX_GRID_CHECKS','MAX_ROWS','MAX_ENDPOINTS','MAX_PAIRS'):
            with self.subTest(constant=constant),patch.object(auto,constant,0 if constant!='MAX_ROWS' else 1):
                self.graph.route.reset_mock();r=self.ask()
                self.assertTrue(r['coverage']['search_truncated'],r)
                # A row cap may still retain a valid option; never call that
                # a complete negative search. Zero graph/grid work cannot
                # produce a verified change.
                if constant!='MAX_ROWS':self.assertFalse(self.changes(r))
                self.assertNotEqual(r['status'],'no_route')
                self.assertLessEqual(r['coverage']['graph_checks'],6)
                if constant=='MAX_GRAPH_CHECKS':self.graph.route.assert_not_called()

    def test_soft_clock_budget_preserves_direct(self):
        import itertools
        self.trip('DIRECT','R3',[('O',sec(14,5)),('D',sec(15,10))])
        with patch.object(auto,'monotonic',side_effect=itertools.chain([0.0],itertools.repeat(11.0))):
            r=self.ask()
        self.assertEqual(r['status'],'ok',r);self.assertTrue(r['coverage']['search_truncated'])
        self.assertFalse(self.changes(r));self.assertTrue(any(j.get('transfers')==0 for j in r['journeys']))

    def test_last_graph_call_overrun_is_partial_and_no_unproven_option(self):
        clock=[0.0];normal=self.graph.route.side_effect
        def slow(*args,**kwargs):
            result=normal(*args,**kwargs);clock[0]=11.0;return result
        self.graph.route.side_effect=slow
        with patch.object(auto,'monotonic',side_effect=lambda:clock[0]):r=self.ask()
        self.assertEqual(r['status'],'partial_no_option',r);self.assertFalse(r['journeys'])
        self.assertTrue(r['coverage']['search_truncated']);self.assertIn('soft_time_budget',r['coverage']['truncation_reasons'])

    def test_automatic_exception_preserves_direct_only_on_unchanged_scope(self):
        self.trip('DIRECT','R3',[('O',sec(14,5)),('D',sec(15,10))])
        self.graph.route.side_effect=RuntimeError('Fixture graph problem')
        r=self.ask();self.assertEqual(r['status'],'ok',r);self.assertFalse(self.changes(r))
        self.assertEqual([j['legs'][0]['trip_id'] for j in r['journeys']],['DIRECT'])
        self.assertTrue(r['coverage']['search_truncated']);self.assertIn('automatic_proof_unavailable',r['coverage']['truncation_reasons'])
        def source_failure(*args,**kwargs):
            self.graph.source_digest.return_value='b'*64
            raise RuntimeError('Fixture graph changed')
        self.graph.route.side_effect=source_failure
        r=self.ask();self.assertEqual(r['status'],'unavailable',r);self.assertFalse(r['journeys'])

if __name__=='__main__':unittest.main()
