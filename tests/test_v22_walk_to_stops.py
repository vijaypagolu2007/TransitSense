import sqlite3
import unittest
from unittest.mock import patch
from test_routing import SCHEMA
from transitsense import walk_to_stops as walk


class Graph:
    available=True
    def __init__(self):self.calls=[];self.digest='a'*64;self.missing=set()
    def source_digest(self):return self.digest
    def route(self,origin,stop,**kwargs):
        self.calls.append((origin,stop,kwargs))
        return None if stop['stop_id'] in self.missing else {'mapped_distance_m':1000-int(stop['stop_id'][1:]) if stop['stop_id'].startswith('S') else 500}


class NearbyWalkTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:');self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO metadata VALUES ('mode','bus')")
        self.conn.execute("INSERT INTO routes VALUES ('R','R','R')")
        self.graph=Graph();self.point={'lat':17.4,'lon':78.5}
        self.stop('D',17.415)
        p=patch.object(walk,'validate_path',side_effect=lambda raw,*args:raw);p.start();self.addCleanup(p.stop)
        # The actual directed graph verifier has independent real-graph tests.
        p=patch.object(walk,'verify_directed_path',return_value=True);p.start();self.addCleanup(p.stop)
    def stop(self,sid,lat,location_type=0):
        self.conn.execute('INSERT INTO stops VALUES(?,?,?,?,?,?)',(sid,sid,lat,78.5,None,location_type))
    def trip(self,sid,*,pickup=0,dropoff=0,downstream=True):
        self.conn.execute('INSERT INTO trips VALUES(?,?,?,?,?)',(sid,'R','S','D',0))
        self.conn.execute('INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)',(sid,1,sid,3600,3600,1,pickup,0))
        if downstream:self.conn.execute('INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)',(sid,2,'D',4000,4000,1,0,dropoff))
    def add(self,n):
        for i in range(n):
            sid='S'+str(i);self.stop(sid,17.4+(i+1)/10000);self.trip(sid)
    def test_exact_boardability_and_no_phantom_routes(self):
        self.add(2)
        for name,pickup,dropoff,down,loc in [('P',1,0,True,0),('Q',0,1,True,0),('T',0,0,False,0),('H',0,0,True,1)]:
            self.stop(name,17.4,loc);self.trip(name,pickup=pickup,dropoff=dropoff,downstream=down)
        self.stop('FAR',17.45);self.trip('FAR')
        self.stop('NO',17.4)
        result=walk.find(self.conn,self.graph,self.point)
        self.assertEqual(result['status'],'ok');self.assertEqual([s['stop_id'] for s in result['candidates']],['S1','S0'])
        self.assertEqual(result['coverage'],{'nearby_stops_considered':2,'walk_checks':2,'search_truncated':False})
        self.assertTrue(all(c[2]=={'max_distance_m':1800,'max_snap_m':30} and c[0]==self.point for c in self.graph.calls))
    def test_shortlist_and_output_cap(self):
        self.add(14)
        result=walk.find(self.conn,self.graph,self.point)
        self.assertEqual(len(self.graph.calls),10);self.assertEqual(len(result['candidates']),5)
        self.assertEqual([s['stop_id'] for s in result['candidates']],['S9','S8','S7','S6','S5'])
        self.assertTrue(result['coverage']['search_truncated'])
    def test_budget_partial_without_supported_path(self):
        self.add(3);self.graph.missing={'S0','S1','S2'}
        with patch.object(walk,'monotonic',side_effect=[0,1,6]):
            result=walk.find(self.conn,self.graph,self.point)
        self.assertEqual(result['status'],'partial_no_supported_paths');self.assertEqual(len(self.graph.calls),1)
        self.assertTrue(result['coverage']['search_truncated'])
        self.graph.calls.clear();result=walk.find(self.conn,self.graph,self.point)
        self.assertEqual(result['status'],'no_supported_paths');self.assertEqual(len(self.graph.calls),3)
    def test_digest_changed_discards_prior_paths(self):
        self.add(2)
        with patch.object(self.graph,'source_digest',side_effect=['a'*64,'b'*64]):
            result=walk.find(self.conn,self.graph,self.point)
        self.assertEqual(result['status'],'unavailable');self.assertEqual(result['candidates'],[])
    def test_invalid_input_and_unavailable_graph_or_index(self):
        with self.assertRaises(ValueError):walk.find(self.conn,self.graph,{'lat':0,'lon':0})
        with self.assertRaises(ValueError):walk.find(self.conn,self.graph,self.point,limit=True)
        self.graph.available=False
        self.assertEqual(walk.find(self.conn,self.graph,self.point)['status'],'unavailable')
        self.graph.available=True;self.conn.execute("UPDATE metadata SET value='metro' WHERE key='mode'")
        self.assertEqual(walk.find(self.conn,self.graph,self.point)['status'],'unavailable');self.assertEqual(self.graph.calls,[])

if __name__=='__main__':unittest.main()
