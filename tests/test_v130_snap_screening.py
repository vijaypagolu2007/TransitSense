"""Strict snap screening is only a bounded prefilter, never a path proof."""
from datetime import timedelta
import unittest
from unittest.mock import patch
import test_v70_point_bus_auto as fixture
from transitsense import point_bus_auto as point


class SnapScreeningTests(unittest.TestCase):
    def setUp(self):
        self.base=fixture.PointAutoTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.conn=self.base.conn

    def ask(self,**kwargs):
        return point.plan(self.conn,self.base.graph,kwargs.pop('origin',fixture.ORIGIN),kwargs.pop('destination',fixture.DEST),fixture.AT,fixture.AT+timedelta(hours=4),**kwargs)

    def decoys(self,n=10):
        # All are closer than O (53m), but outside 30m of any snap node.
        for i in range(n):
            name=f'Z{i:02d}'
            coord=(17.3900+i*.000001,78.4991)
            self.conn.execute('INSERT INTO stops VALUES (?,?,?,?,?,?)',(name,name,*coord,None,0))
            self.base.trip('D'+name,'R3',[(name,fixture.seconds(14,7)),('D',fixture.seconds(15,0))])
        self.base.trip('DIRECT','R3',[('O',fixture.seconds(14,7)),('D',fixture.seconds(15,0))])

    def test_farther_valid_after_ten_unsnappable(self):
        self.decoys()
        previous=self.ask(allow_transfer=False)
        self.assertFalse(previous['journeys'])
        self.assertNotIn('snap_screening',previous['coverage'])
        screened=self.ask(allow_transfer=False,snap_screening=True)
        self.assertEqual(screened['status'],'ok',screened)
        self.assertEqual(screened['journeys'][0]['legs'][0]['trip_id'],'DIRECT')
        c=screened['coverage'];self.assertGreaterEqual(c['snap_screen_rejections'],10)
        self.assertLess(c['graph_route_calls'],previous['coverage']['graph_route_calls'])
        self.assertLessEqual(c['snap_probes'],point.MAX_SNAP_PROBES)
        self.assertLessEqual(c['pair_checks'],point.MAX_PAIR_CHECKS)
        self.assertTrue(all(w['type']=='osm_pedestrian_path' for w in screened['journeys'][0]['walks']))

    def test_reverse_access_is_not_a_path(self):
        self.decoys()
        self.base.graph=self.base.make_graph(reverse_access=True)
        result=self.ask(allow_transfer=False,snap_screening=True)
        self.assertFalse(result['journeys'])
        self.assertGreater(result['coverage']['graph_route_calls'],0)

    def test_reverse_transfer_is_not_a_path(self):
        self.base.graph=self.base.make_graph(reverse_transfer=True)
        self.assertFalse(self.ask(snap_screening=True)['journeys'])

    def test_exact_coordinate_no_walk_even_with_screen(self):
        a=dict(zip(('lat','lon'),fixture.STOPS['O']));b=dict(zip(('lat','lon'),fixture.STOPS['D']))
        result=self.ask(snap_screening=True,origin=a,destination=b)
        self.assertEqual(result['status'],'ok')
        self.assertTrue(all(w['type']=='exact_indexed_stop' and w['path']==[] for w in (result['journeys'][0]['walks'][0],result['journeys'][0]['walks'][-1])))

    def test_screen_probe_cap_is_partial(self):
        self.decoys()
        with patch.object(point,'MAX_SNAP_PROBES',2):
            result=self.ask(allow_transfer=False,snap_screening=True)
        self.assertFalse(result['journeys']);self.assertIn('snap_probe_cap',result['coverage']['truncation_reasons'])
        self.assertLessEqual(result['coverage']['snap_probes'],2)

    def test_nearest_screen_candidate_cap(self):
        self.decoys(n=30)
        result=self.ask(allow_transfer=False,snap_screening=True)
        self.assertFalse(result['journeys']);self.assertIn('access_shortlist_cap',result['coverage']['truncation_reasons'])
        self.assertLessEqual(result['coverage']['graph_route_calls'],point.MAX_GRAPH_CALLS)

    def test_no_graph_scope_fails_closed(self):
        with patch.object(self.base.graph,'source_digest',return_value='0'*64):
            result=self.ask(snap_screening=True)
        self.assertFalse(result['journeys']);self.assertIn('snap_screen_source_unavailable',result['coverage']['truncation_reasons'])

    def test_strict_bool(self):
        self.assertEqual(self.ask(snap_screening='yes')['status'],'invalid_request')
