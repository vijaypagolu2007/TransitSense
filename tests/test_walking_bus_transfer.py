"""Bounded four-stop planner orchestration with indexed synthetic schedules."""
import copy,sqlite3,unittest
from datetime import datetime
from unittest.mock import Mock,patch
from transitsense import gtfs,routing,walking
from transitsense.walking_bus_transfer import plan
from test_v22_walk_policy import fixture

AT=datetime(2026,12,25,14,tzinfo=routing.IST)

class WalkingBusTransferPlannerTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:');self.addCleanup(self.conn.close)
        self.conn.executescript(gtfs.SCHEMA);self.conn.executescript(gtfs.INDEXES)
        self.conn.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','bus'),('feed_version','fixture-v23'),('sha256','a'*64),('source','fixture')])
        raw,p,s=fixture()
        self.conn.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)',[
            ('O','Origin',17.39,78.5,None,0),('A','Alight',p['lat'],p['lon'],None,0),
            ('B','Board',s['lat'],s['lon'],None,0),('D','Destination',17.42,78.5,None,0)])
        self.conn.executemany('INSERT INTO routes VALUES (?,?,?)',[('R1','280','First'),('R2','113','Second')])
        self.conn.executemany('INSERT INTO trips VALUES (?,?,?,?,?)',[
            ('F','R1','S','Alight',0),('TOO_SHORT','R2','S','Destination',0),('L','R2','S','Destination',0)])
        self.conn.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
        def sec(h,m):return h*3600+m*60
        rows=[]
        for tid,a,b,dep,arr in [('F','O','A',sec(14,5),sec(14,15)),('TOO_SHORT','B','D',sec(14,19),sec(14,40)),('L','B','D',sec(14,30),sec(14,50))]:
            rows.extend([(tid,1,a,dep,dep,1,0,0),(tid,2,b,arr,arr,1,0,0)])
        self.conn.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',rows)
        self.graph=Mock();self.graph.available=True;self.graph.source_digest.return_value=walking.SOURCE_SHA256
        self.graph.route.return_value=raw
        self.proof=self.enterContext(patch('transitsense.walking_bus_transfer.verify_directed_path',return_value=True))

    def ask(self,ids=('O','A','B','D'),deadline=None):return plan(self.conn,self.graph,*ids,AT,deadline)

    def test_supported_longer_connection_not_short(self):
        r=self.ask();self.assertEqual(r['status'],'ok',r);self.assertEqual(r['recommended_index'],0)
        j=r['journeys'][0];self.assertEqual([l['trip_id'] for l in j['legs']],['F','L'])
        self.assertEqual(len(j['walks']),1);self.assertEqual(j['walks'][0]['kind'],'transfer')
        t=j['transfer'];self.assertGreaterEqual(t['actual_wait_seconds'],300)
        self.assertEqual(t['actual_connection_seconds'],900)
        self.assertEqual(t['actual_wait_seconds'],900-t['mapped_walk_seconds']-t['assumed_gap_seconds'])
        self.assertEqual(r['coverage']['planning_calls'],2);self.graph.route.assert_called_once();self.proof.assert_called_once()

    def test_invalid_scope_and_prohibited_stop_change_before_walk(self):
        self.assertEqual(self.ask(('O','A','A','D'))['status'],'invalid_request');self.graph.route.assert_not_called()
        self.conn.execute("INSERT INTO transfers VALUES ('A','B',3,NULL)")
        self.assertEqual(self.ask()['status'],'no_route');self.graph.route.assert_not_called();self.proof.assert_not_called()

    def test_graph_proof_budget_and_source_change_fail_closed(self):
        self.proof.return_value=None
        r=self.ask();self.assertEqual(r['status'],'partial_no_option');self.assertTrue(r['coverage']['search_truncated']);self.assertEqual(r['coverage']['planning_calls'],0)
        self.proof.return_value=True;self.graph.source_digest.side_effect=[walking.SOURCE_SHA256,'b'*64]
        r=self.ask();self.assertEqual(r['status'],'unavailable');self.assertFalse(r['journeys'])

    def test_exact_leg_proof_rejects_forged_timing(self):
        real=routing.plan_journeys
        def corrupted(*args,**kwargs):
            result=copy.deepcopy(real(*args,**kwargs))
            for j in result.get('journeys',[]):j['legs'][0]['direction_id']=1
            return result
        with patch('transitsense.walking_bus_transfer.routing.plan_journeys',side_effect=corrupted):
            r=self.ask();self.assertNotEqual(r['status'],'ok');self.assertFalse(r['journeys'])

    def test_bounded_calls_and_deduplicated_partial_options(self):
        real=routing.plan_journeys
        def oversupply(*args,**kwargs):
            result=real(*args,**kwargs)
            if args[1]=='O' and result.get('journeys'):result['journeys']=result['journeys']*3
            return result
        with patch('transitsense.walking_bus_transfer.routing.plan_journeys',side_effect=oversupply) as calls:
            r=self.ask();self.assertEqual(r['status'],'ok',r);self.assertEqual(len(r['journeys']),1)
            self.assertTrue(r['coverage']['search_truncated']);self.assertLessEqual(calls.call_count,4)

if __name__=='__main__':unittest.main()
