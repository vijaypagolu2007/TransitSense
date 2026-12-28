"""Independent small exact GTFS / OSM graph fixtures for point Bus + Walk."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from transitsense import gtfs, point_bus_auto as point, routing, walking


AT=datetime(2026,12,25,14,tzinfo=routing.IST)
ORIGIN={'lat':17.3900,'lon':78.4995,'name':'Original public point'}
DEST={'lat':17.4200,'lon':78.5005,'name':'Final public point'}
STOPS={'O':(17.3900,78.5000),'A':(17.4000,78.5000),
       'B':(17.4012,78.5000),'D':(17.4200,78.5000)}


def seconds(h,m):return h*3600+m*60


class PointAutoTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(':memory:');self.addCleanup(self.conn.close)
        self.conn.executescript(gtfs.SCHEMA);self.conn.executescript(gtfs.INDEXES)
        self.conn.executemany('INSERT INTO metadata VALUES (?,?)',[(
            'mode','bus'),('feed_version','fixture-v70'),('sha256','a'*64),('source','fixture')])
        self.conn.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)',[(s,s,*v,None,0) for s,v in STOPS.items()])
        self.conn.executemany('INSERT INTO routes VALUES (?,?,?)',[('R1','280','First'),('R2','113','Second'),('R3','10','Direct')])
        self.conn.execute("INSERT INTO calendar VALUES ('S',1,1,1,1,1,1,1,'20261225','20261225')")
        self.trip('F','R1',[('O',seconds(14,5)),('A',seconds(14,15))])
        self.trip('SHORT','R2',[('B',seconds(14,19)),('D',seconds(14,40))])
        self.trip('L','R2',[('B',seconds(14,30)),('D',seconds(14,50))])
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.graph=self.make_graph()

    def trip(self,tid,route,stops):
        self.conn.execute('INSERT INTO trips VALUES (?,?,?,?,?)',(tid,route,'S','Destination',0))
        self.conn.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',[(tid,i,s,t,t,1,0,0) for i,(s,t) in enumerate(stops,1)])

    def make_graph(self, *, reverse_access=False,reverse_egress=False,reverse_transfer=False,extra_access=False):
        target=Path(self.tmp.name)/'walk.sqlite3'
        target.unlink(missing_ok=True)
        nodes=[(1,ORIGIN['lat'],ORIGIN['lon'],{}),(2,*STOPS['O'],{}),(3,*STOPS['A'],{}),
               (4,*STOPS['B'],{}),(5,*STOPS['D'],{}),(6,DEST['lat'],DEST['lon'],{})]
        ways=[((2,1) if reverse_access else (1,2),{'highway':'footway','oneway:foot':'yes'}),
              ((4,3) if reverse_transfer else (3,4),{'highway':'footway','oneway:foot':'yes'}),
              ((6,5) if reverse_egress else (5,6),{'highway':'footway','oneway:foot':'yes'})]
        if extra_access:
            nodes.append((7,17.3904,78.5000,{}))
            ways.append(((1,7),{'highway':'footway','oneway:foot':'yes'}))
        walking._build_graph_from_records(nodes,ways,target)
        return walking.WalkingGraph(Path(self.tmp.name))

    def ask(self, *, deadline=None, allow_transfer=True, origin=ORIGIN, destination=DEST, depart=AT):
        return point.plan(self.conn,self.graph,origin,destination,depart,deadline,allow_transfer=allow_transfer)

    def changes(self,r):return [j for j in r['journeys'] if j['transfers']==1]

    def check_walk(self,w,kind,start,end):
        self.assertEqual(w['kind'],kind)
        self.assertEqual(w['type'],'osm_pedestrian_path')
        self.assertEqual((w['path'][0]['lat'],w['path'][0]['lon']),start)
        self.assertEqual((w['path'][-1]['lat'],w['path'][-1]['lon']),end)
        self.assertEqual(w['elapsed_seconds'],w['mapped_walk_seconds']+w['assumed_gap_seconds'])
        self.assertEqual(datetime.fromisoformat(w['arrival'])-datetime.fromisoformat(w['departure']),timedelta(seconds=w['elapsed_seconds']))
        self.assertEqual(w['evidence']['sha256'],walking.SOURCE_SHA256)

    def test_three_directed_walks_and_final_arrival(self):
        out=self.ask(deadline=AT+timedelta(minutes=50,seconds=10))
        self.assertEqual(out['status'],'ok',out)
        self.assertEqual(out['origin'],ORIGIN);self.assertEqual(out['destination'],DEST)
        j=self.changes(out)[0]
        self.assertEqual([l['trip_id'] for l in j['legs']],['F','L'])
        self.assertEqual([w['kind'] for w in j['walks']],['access','transfer','egress'])
        self.check_walk(j['walks'][0],'access',(ORIGIN['lat'],ORIGIN['lon']),STOPS['O'])
        self.check_walk(j['walks'][1],'transfer',STOPS['A'],STOPS['B'])
        self.check_walk(j['walks'][2],'egress',STOPS['D'],(DEST['lat'],DEST['lon']))
        self.assertEqual(datetime.fromisoformat(j['arrival']),AT+timedelta(minutes=50,seconds=j['walks'][-1]['elapsed_seconds']))
        self.assertEqual(j['scheduled_deadline_status'],'schedule_suggests_after_deadline')
        self.assertIsNone(out['recommended_index'])
        self.assertEqual(j['transfer']['actual_connection_seconds'],900)
        self.assertGreaterEqual(j['transfer']['actual_wait_seconds'],300)
        self.assertEqual(j['transfer']['actual_wait_seconds'],900-j['walks'][1]['elapsed_seconds'])
        self.assertFalse(out['live_requested']);self.assertFalse(out['saved_profile'])

    def test_direct_only_and_bounded_comparison(self):
        self.assertEqual(self.ask(allow_transfer=False)['journeys'],[])
        self.trip('DIRECT','R3',[('O',seconds(14,6)),('D',seconds(15,10))])
        direct=self.ask(allow_transfer=False)
        self.assertEqual(direct['status'],'ok',direct)
        self.assertEqual([j['transfers'] for j in direct['journeys']],[0])
        self.assertEqual([w['kind'] for w in direct['journeys'][0]['walks']],['access','egress'])
        compared=self.ask()
        self.assertEqual({j['transfers'] for j in compared['journeys']},{0,1})
        self.assertEqual(compared['journeys'][0]['transfers'],1)
        self.assertLessEqual(compared['coverage']['graph_calls'],point.MAX_GRAPH_CALLS)
        self.assertLessEqual(compared['coverage']['pair_checks'],point.MAX_PAIR_CHECKS)

    def test_exact_indexed_stop_coordinate_is_not_an_invented_walk(self):
        a={'lat':STOPS['O'][0],'lon':STOPS['O'][1],'name':'Selected O'}
        b={'lat':STOPS['D'][0],'lon':STOPS['D'][1],'name':'Selected D'}
        out=self.ask(origin=a,destination=b)
        self.assertEqual(out['status'],'ok',out)
        j=self.changes(out)[0]
        for w,sid in ((j['walks'][0],'O'),(j['walks'][-1],'D')):
            self.assertEqual(w['type'],'exact_indexed_stop')
            self.assertEqual(w['path'],[])
            self.assertEqual(w['departure'],w['arrival'])
            self.assertEqual(w['evidence']['sha256'],'a'*64)
            self.assertEqual(w['evidence']['stop_id'],sid)
            for k in ('distance_m','mapped_distance_m','estimated_seconds','mapped_walk_seconds','origin_snap_m','destination_snap_m','elapsed_seconds','assumed_gap_seconds'):
                self.assertEqual(w[k],0)
        self.assertEqual(j['arrival'],(AT+timedelta(minutes=50)).isoformat())

    def add_alternate(self):
        self.conn.execute("INSERT INTO stops VALUES ('O2','Alternate origin',17.3904,78.5000,NULL,0)")
        self.trip('ALT','R3',[('O2',seconds(14,7)),('D',seconds(15,12))])
        self.graph=self.make_graph(extra_access=True)

    def test_prefilter_reserves_connecting_pair_despite_longer_access(self):
        self.add_alternate()
        with patch.object(point,'MAX_PAIR_CHECKS',1):
            answer=self.ask(allow_transfer=False)
        self.assertEqual(answer['status'],'ok',answer)
        self.assertEqual(answer['journeys'][0]['legs'][0]['trip_id'],'ALT')
        self.assertGreaterEqual(answer['coverage']['direct_pair_prefilters'],2)

    def test_later_busy_pair_preserves_prior_fully_verified_result(self):
        self.trip('DIRECT','R3',[('O',seconds(14,6)),('D',seconds(15,10))])
        self.add_alternate()
        original=point.auto_walking_transfer.plan
        calls=[0]
        def busy(*args,**kwargs):
            calls[0]+=1
            if calls[0]>1:
                raise sqlite3.OperationalError('fixture busy')
            return original(*args,**kwargs)
        with patch.object(point.auto_walking_transfer,'plan',side_effect=busy):
            out=self.ask()
        self.assertGreater(calls[0],1)
        self.assertEqual(out['status'],'ok',out)
        self.assertIn('pair_search_unavailable',out['coverage']['truncation_reasons'])
        self.assertTrue(out['journeys'])

    def test_later_soft_timeout_preserves_prior_verified_result(self):
        self.trip('DIRECT','R3',[('O',seconds(14,6)),('D',seconds(15,10))])
        self.add_alternate()
        original=point.auto_walking_transfer.plan
        clock=[0.0];calls=[0]
        def slow(*args,**kwargs):
            calls[0]+=1
            if calls[0]>1:
                clock[0]=point.MAX_SECONDS+1
                return {'status':'ok','journeys':[{'invalid':'unverified candidate'}]}
            return original(*args,**kwargs)
        with patch.object(point,'monotonic',side_effect=lambda:clock[0]),patch.object(point.auto_walking_transfer,'plan',side_effect=slow):
            out=self.ask()
        self.assertGreater(calls[0],1)
        self.assertEqual(out['status'],'ok',out)
        self.assertIn('soft_time_budget',out['coverage']['truncation_reasons'])
        self.assertTrue(all('legs' in j for j in out['journeys']))

    def test_reverse_topology_rejects_each_walk(self):
        for arg in ('reverse_access','reverse_egress','reverse_transfer'):
            with self.subTest(arg=arg):
                self.graph=self.make_graph(**{arg:True})
                self.assertEqual(self.ask()['journeys'],[])

    def test_transfer_prohibition_and_minimum(self):
        self.conn.execute("INSERT INTO transfers VALUES ('A','B',3,NULL)")
        self.assertEqual(self.ask()['journeys'],[])
        self.conn.execute("DELETE FROM transfers")
        self.conn.execute("INSERT INTO transfers VALUES ('A','B',2,901)")
        self.assertEqual(self.ask()['journeys'],[])

    def test_wrong_service_date_and_pickup_dropoff(self):
        self.assertEqual(self.ask(depart=AT+timedelta(days=1))['journeys'],[])
        self.conn.execute("UPDATE stop_times SET pickup_type=1 WHERE stop_id='O'")
        self.assertEqual(self.ask()['journeys'],[])
        self.conn.execute("UPDATE stop_times SET pickup_type=0 WHERE stop_id='O'")
        self.conn.execute("UPDATE stop_times SET drop_off_type=1 WHERE stop_id='D'")
        self.assertEqual(self.ask()['journeys'],[])

    def test_no_hidden_endpoint_relocation(self):
        # Map point just beyond the allowed 30 m origin snap from either mapped node.
        shifted={**ORIGIN,'lat':ORIGIN['lat']-.001}
        out=self.ask(origin=shifted)
        self.assertEqual(out['origin'],shifted)
        self.assertEqual(out['journeys'],[])
        self.assertEqual(out['coverage']['candidate_access_count'],0)

    def test_partial_work_caps_do_not_claim_absence(self):
        for name,val in (('MAX_GRAPH_CALLS',1),('MAX_PAIR_CHECKS',0),('MAX_SQL_STOPS',0)):
            with self.subTest(name=name),patch.object(point,name,val):
                out=self.ask()
                self.assertEqual(out['status'],'partial_no_option',out)
                self.assertTrue(out['coverage']['search_truncated'])

    def test_invalid_inputs_and_missing_graph(self):
        for request in ({'origin':{'lat':True,'lon':78.5}}, {'destination':ORIGIN}, {'allow_transfer':1}, {'deadline':AT}):
            with self.subTest(request=request):
                self.assertEqual(self.ask(**request)['status'],'invalid_request')
        self.graph.available=False
        self.assertEqual(self.ask()['status'],'unavailable')

    def test_scope_change_discards_valid_walk(self):
        real=self.graph.source_digest
        count=[0]
        def change():
            count[0]+=1
            return real() if count[0]<2 else 'b'*64
        with patch.object(self.graph,'source_digest',side_effect=change):
            out=self.ask()
        self.assertEqual(out['status'],'unavailable')
        self.assertEqual(out['journeys'],[])

if __name__=='__main__':unittest.main()
