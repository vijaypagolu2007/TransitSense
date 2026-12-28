from contextlib import contextmanager
from copy import deepcopy
import json,sqlite3,unittest
from unittest.mock import patch
from transitsense import walking,access_points as ap
class MemoryGraph(walking.WalkingGraph):
    def __init__(self):
        self.conn=sqlite3.connect(':memory:');self.conn.executescript(walking.SCHEMA)
        self.conn.executemany('INSERT INTO metadata VALUES (?,?)',walking._base_metadata().items())
        self.points=[(17.4000,78.5000+.0007*i) for i in range(7)]
        self.conn.executemany('INSERT INTO nodes VALUES (?,?,?,1)',((900001+i,*p) for i,p in enumerate(self.points)))
        self.conn.executemany('INSERT INTO edges VALUES (?,?,?)',((900001+i,900002+i,walking.distance_m(a,b)) for i,(a,b) in enumerate(zip(self.points,self.points[1:]))))
        self.available=True
    @contextmanager
    def _open(self):yield self.conn
    def close(self):self.conn.close()
def fixture(pickup=0,dropoff=0,stop_lat=17.4000):
    g=MemoryGraph();c=sqlite3.connect(':memory:')
    c.executescript('CREATE TABLE stops(stop_id TEXT,name TEXT,lat REAL,lon REAL); CREATE TABLE stop_times(trip_id TEXT,sequence INTEGER,stop_id TEXT,arrival INTEGER,departure INTEGER,pickup_type INTEGER,drop_off_type INTEGER);')
    c.execute('INSERT INTO stops VALUES (?,?,?,?)',('S','Public bus stop',stop_lat,g.points[3][1]))
    c.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?)',[('T',1,'BEFORE',100,100,0,0),('T',2,'S',200,200,pickup,dropoff),('T',3,'AFTER',300,300,0,0)])
    return c,g
class AccessPointsTests(unittest.TestCase):
    def setUp(self):
        self.c,self.g=fixture();self.addCleanup(self.c.close);self.addCleanup(self.g.close)
        self.landmark={'name':'Public landmark anchor','lat':17.4005,'lon':self.g.points[3][1]}
    def suggest(self,direction,**kw):return ap.suggest_access_points(self.c,self.g,self.landmark,direction,**kw)
    def test_real_direction_and_explicit_displacement(self):
        original=deepcopy(self.landmark)
        for direction in ('access','egress'):
            r=self.suggest(direction);self.assertEqual(r['status'],'ok',r)
            self.assertGreaterEqual(len(r['candidates']),2);self.assertLessEqual(len(r['candidates']),5)
            stop_lon=self.g.points[3][1]
            for x in r['candidates']:
                self.assertEqual(x['candidate_snap_m'],0);self.assertLessEqual(x['stop_snap_m'],30)
                self.assertEqual(x['stop_id'],'S');self.assertEqual(x['stop_name'],'Public bus stop');self.assertEqual(x['walk_source_sha256'],walking.SOURCE_SHA256)
                self.assertGreater(x['straight_line_m'],0);self.assertLessEqual(x['straight_line_m'],400)
                self.assertNotIn('900001',json.dumps(x));self.assertNotIn('900004',json.dumps(x))
                p=x['proof_path'];chosen={'lat':x['lat'],'lon':x['lon']}
                if direction=='access':self.assertLess(x['lon'],stop_lon);self.assertEqual(p[0],chosen)
                else:self.assertGreater(x['lon'],stop_lon);self.assertEqual(p[-1],chosen)
                self.assertTrue(all(b['lon']>a['lon'] for a,b in zip(p,p[1:])))
                self.assertNotIn({'lat':self.landmark['lat'],'lon':self.landmark['lon']},p)
            for i,a in enumerate(r['candidates']):
                for b in r['candidates'][i+1:]:self.assertGreaterEqual(walking.distance_m((a['lat'],a['lon']),(b['lat'],b['lon'])),ap.MIN_SEPARATION_M)
            self.assertEqual([x['straight_line_m'] for x in r['candidates']],sorted(x['straight_line_m'] for x in r['candidates']))
        self.assertEqual(self.landmark,original)
    def test_explicit_800_not_silent_radius_expansion(self):
        self.landmark['lat']=17.4046
        a=self.suggest('access',radius_m=400);self.assertEqual(a['status'],'no_candidates');self.assertEqual(a['candidates'],[])
        b=self.suggest('access',radius_m=800);self.assertEqual(b['status'],'ok');self.assertTrue(all(400<x['straight_line_m']<=800 for x in b['candidates']))
    def test_boarding_alighting_constraints_and_snap(self):
        c,g=fixture(pickup=1,dropoff=0);self.addCleanup(c.close);self.addCleanup(g.close)
        a=ap.suggest_access_points(c,g,self.landmark,'access');self.assertFalse(a['candidates'])
        self.assertEqual(ap.suggest_access_points(c,g,self.landmark,'egress')['status'],'ok')
        c2,g2=fixture(stop_lat=17.4004);self.addCleanup(c2.close);self.addCleanup(g2.close)
        self.assertFalse(ap.suggest_access_points(c2,g2,self.landmark,'access')['candidates'])
    def test_bounded_checks_and_input(self):
        with patch.object(ap,'SOFT_BUDGET_SECONDS',0):
            r=self.suggest('access');self.assertFalse(r['candidates']);self.assertTrue(r['coverage']['search_truncated']);self.assertEqual(r['coverage']['path_checks'],0)
        r=self.suggest('access',limit=1);self.assertEqual(len(r['candidates']),1)
        self.assertLessEqual(r['coverage']['candidate_checks'],ap.MAX_CANDIDATE_CHECKS);self.assertLessEqual(r['coverage']['path_checks'],ap.MAX_PATH_CHECKS)
        with self.assertRaises(ValueError):self.suggest('access',radius_m=401)
        with self.assertRaises(ValueError):self.suggest('unknown')
        with self.assertRaises(ValueError):self.suggest('access',limit=6)
    def test_round_robin_spends_first_path_on_distinct_candidates(self):
        calls=[]
        def miss(graph,p,stop,direction,digest):
            calls.append((p['lat'],p['lon']));return None
        self.c.execute('INSERT INTO stops VALUES (?,?,?,?)',('S2','Second bus stop',17.4,self.g.points[4][1]))
        self.c.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?)',[('U',1,'BEFORE',100,100,0,0),('U',2,'S2',200,200,0,0),('U',3,'AFTER',300,300,0,0)])
        with patch.object(ap,'MAX_PATH_CHECKS',2),patch.object(ap,'_proof',side_effect=miss):
            r=self.suggest('access')
        self.assertEqual(len(calls),2);self.assertNotEqual(calls[0],calls[1]);self.assertTrue(r['coverage']['search_truncated'])
        self.assertEqual(r['candidates'],[])
if __name__=='__main__':unittest.main()
