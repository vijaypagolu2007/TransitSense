"""Map-first transient planning, read-only geometry and proximity regressions."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from transitsense import gtfs, map_geometry, map_snapshot
from transitsense.console import ConsoleService
from test_agent import FILES, ScriptedModel
from transitsense.gemini import GeminiError

IST=timezone(timedelta(hours=5,minutes=30))
NOW=datetime(2026,12,25,8,0,tzinfo=IST)


class MapPlanningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp=TemporaryDirectory();cls.addClassCleanup(tmp.cleanup);cls.index=Path(tmp.name)
        for mode in ('bus','metro'):
            arc=cls.index/(mode+'.zip')
            with ZipFile(arc,'w') as z:
                for k,v in FILES.items():z.writestr(k,v)
            gtfs.build_index(mode,cls.index/(mode+'.sqlite3'),arc)

    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.mem=Path(tmp.name)/'memory.sqlite3'
        self.calls=[]
        def fail_if_fetched():
            self.calls.append('live');raise AssertionError('Unexpected live call')
        self.s=ConsoleService(self.index,self.mem,clock=lambda:NOW,live_factory=fail_if_fetched)

    def plan(self,**kw):
        return self.s.dispatch('plan',{'mode':'bus','origin_id':'beta','destination_id':'gamma',
                                      'depart_at':NOW.isoformat(),'max_transfers':0,**kw})

    def test_transient_plan_geometry_exact_slice_without_memory_or_live(self):
        with patch('transitsense.commutes.get_commute_observation',side_effect=AssertionError('memory read')):
            result=self.plan(arrive_by='08:20')
        self.assertEqual(result['status'],'ok',result)
        self.assertIsNone(result['commute']['name']);self.assertFalse(result['saved_profile'])
        self.assertIsNone(result['previous_observation']);self.assertIsNone(result['observation_change'])
        self.assertEqual(result['selected'],0)
        leg=result['journeys'][0]['legs'][0];geo=leg['geometry']
        self.assertEqual(geo['type'],'stop_sequence_schematic')
        self.assertEqual([(p['stop_id'],p['sequence'],p['lat'],p['lon']) for p in geo['points']],
                         [('beta',2,17.42,78.52),('gamma',3,17.43,78.53)])
        self.assertIn('only actual indexed stops',geo['note']);self.assertIn('No connecting line',geo['note']);self.assertEqual(result['live_evidence']['status'],'not_evaluated')
        self.assertFalse(self.mem.exists());self.assertFalse(self.calls)

    def test_saved_check_also_has_geometry(self):
        save=self.s.dispatch('save',{'mode':'metro','name':'test','origin_id':'beta','destination_id':'gamma',
                                    'depart_time':'08:00','max_transfers':0})
        self.assertEqual(save['status'],'ok',save)
        result=self.s.dispatch('check',{'name':'test','depart_at':NOW.isoformat()})
        self.assertTrue(result['saved_profile']);self.assertEqual(result['journeys'][0]['legs'][0]['geometry']['points'][0]['name'],'Beta')
        self.assertFalse(self.calls)

    def test_deadline_exclusion_does_not_fetch_even_if_live_requested(self):
        result=self.plan(arrive_by='08:19',live=True)
        self.assertEqual(result['status'],'no_route',result);self.assertFalse(result['journeys'])
        self.assertGreaterEqual(result['deadline_excluded'],1);self.assertFalse(self.calls)

    def test_explicit_dated_deadline(self):
        self.assertEqual(self.plan(arrive_by='2026-12-25T08:20:00+05:30')['status'],'ok')
        self.assertEqual(self.plan(arrive_by='2026-12-25T08:19:00+05:30')['status'],'no_route')

    def test_invalid_transient_input_does_not_fetch_or_save(self):
        for kw in ({'origin_id':'missing'},{'destination_id':'beta'},{'mode':'mixed'},
                   {'arrive_by':'yesterday'},{'depart_at':'now'},{'max_transfers':True},
                   {'remember':True},{'live':'true'},{'arrive_by':['08:20']}):
            with self.subTest(kw=kw):self.assertEqual(self.plan(**kw)['status'],'invalid_request')
        self.assertFalse(self.mem.exists());self.assertFalse(self.calls)

    def test_nearby_pin_is_local_and_excludes_unserved_parent(self):
        result=self.s.dispatch('nearby',{'mode':'metro','lat':17.4,'lon':78.5,'limit':3})
        self.assertEqual(result['status'],'ok',result)
        self.assertEqual(result['candidates'][0]['stop_id'],'alpha-east')
        self.assertEqual(result['candidates'][0]['distance_m'],0)
        self.assertNotIn('alpha',[x['stop_id'] for x in result['candidates']])
        self.assertEqual([x['distance_m'] for x in result['candidates']],sorted(x['distance_m'] for x in result['candidates']))
        self.assertIn('not walking',result['note']);self.assertFalse(self.mem.exists());self.assertFalse(self.calls)

    def test_nearby_rejects_invalid_and_outside_bbox(self):
        for kw in ({'lat':True},{'lat':float('inf')},{'lat':2.0},{'lon':'78.5'},{'limit':11}):
            result=self.s.dispatch('nearby',{'mode':'bus','lat':17.4,'lon':78.5,**kw})
            self.assertEqual(result['status'],'invalid_request',result)

    def test_geometry_rejects_wrong_route_or_exact_endpoint(self):
        result=self.plan();leg=result['journeys'][0]['legs'][0]
        with closing(gtfs.open_index(self.index/'bus.sqlite3')) as conn:
            self.assertIsNone(map_geometry.leg_geometry(conn,{**leg,'route_id':'OTHER'}))
            self.assertIsNone(map_geometry.leg_geometry(conn,{**leg,'from_stop_id':'alpha-east'}))
            self.assertIsNone(map_geometry.leg_geometry(conn,{**leg,'from_sequence':3}))

    def test_live_requires_explicit_opt_in_and_metro_does_not_fetch(self):
        with patch('transitsense.console.get_json',side_effect=AssertionError('unexpected fetch')) as fetch:
            self.assertEqual(self.s.dispatch('map-snapshot',{'mode':'bus'})['status'],'invalid_request')
            self.assertEqual(self.s.dispatch('map-snapshot',{'mode':'bus','live':False})['status'],'invalid_request')
            self.assertEqual(self.s.dispatch('map-snapshot',{'mode':'bus','route_ids':['R']*11,'live':True})['status'],'invalid_request')
            r=self.s.dispatch('map-snapshot',{'mode':'metro','live':True});self.assertEqual(r['status'],'not_supported');self.assertEqual(r['observations'],[])
            self.assertFalse(fetch.called)

    def test_model_rate_limit_leaves_deterministic_plan_working(self):
        result=self.s.dispatch('save',{'mode':'bus','name':'test','origin_id':'beta','destination_id':'gamma',
                                      'depart_time':'08:00','max_transfers':0})
        self.assertEqual(result['status'],'ok')
        model=ScriptedModel([GeminiError('Gemini rate limit or quota exceeded (HTTP 429).')])
        self.s.model_factory=lambda: model
        response=self.s.dispatch('ask',{'name':'test','depart_at':NOW.isoformat(),'live':False})
        self.assertEqual(response['status'],'unavailable',response)
        self.assertEqual(model.calls,1)
        self.assertEqual(self.plan()['status'],'ok')
        self.assertEqual(model.calls,1)
        self.assertFalse(self.calls)

    def test_map_snapshot_shared_throttle_with_live_fetch(self):
        now=int(NOW.timestamp());version='agent-fixture-v1'
        data={map_snapshot.BUS_STATUS:{'ok':True,'feed_time':now},
              map_snapshot.POSITIONS:{'header':{'timestamp':now,'feedVersion':version},'entity':[]}}
        with patch('transitsense.console.get_json',side_effect=lambda u:data[u]) as fetch:
            self.s.dispatch('map-snapshot',{'mode':'bus','live':True,'route_ids':['R']})
            self.s.dispatch('map-snapshot',{'mode':'bus','live':True,'route_ids':['R']})
            self.s._fetch(map_snapshot.POSITIONS)
            # Every URL fetched at most once under shared 30s cache.
            calls=[x.args[0] for x in fetch.call_args_list]
            self.assertEqual(len(calls),len(set(calls)));self.assertIn(map_snapshot.BUS_STATUS,calls)
            self.assertIn(map_snapshot.POSITIONS,calls)
        self.assertFalse(self.mem.exists())
