"""V13 screening is explicit, bounded and schedule-only at the API edge."""
import unittest
from unittest.mock import patch
import test_v70_point_api as f
from transitsense import point_bus_auto as point


class V13SnapAPITests(unittest.TestCase):
    def test_opt_in_legacy_compatibility_and_shapes(self):
        with f.fixture() as (svc,_):
            a=svc.dispatch('auto-point-bus',f.request())
            b=svc.dispatch('auto-point-bus',f.request(snap_screening=True))
            c=svc.dispatch('auto-point-bus',f.request(snap_screening=False))
            self.assertEqual(a['status'],'ok');self.assertEqual(b['status'],'ok');self.assertEqual(c['status'],'ok')
            self.assertNotIn('snap_screening',a['coverage']);self.assertNotIn('snap_screening',c['coverage'])
            self.assertIs(b['coverage']['snap_screening'],True)
            self.assertEqual(a['journeys'],b['journeys']);self.assertEqual(a['journeys'],c['journeys'])
            self.assertEqual(b['journeys'][0]['legs'][0]['geometry']['type'],'gtfs_shape')
            self.assertFalse(b['live_requested']);self.assertFalse(b['saved_profile'])
            self.assertLessEqual(b['coverage']['graph_route_calls'],point.MAX_GRAPH_CALLS)
            self.assertLessEqual(b['coverage']['pair_checks'],point.MAX_PAIR_CHECKS)

    def test_strict_bool_rejected_without_core_work(self):
        with f.fixture() as (svc,_),patch.object(point,'plan') as plan:
            for value in (1,0,'true','false',None,[],{}):
                with self.subTest(value=value):
                    r=svc.dispatch('auto-point-bus',f.request(snap_screening=value))
                    self.assertEqual(r['status'],'invalid_request')
            plan.assert_not_called()

    def test_missing_or_oversized_budget_fails_closed(self):
        with f.fixture() as (svc,_):
            original=point.plan
            for change in ({'snap_screening':False},{'snap_probes':135}, {'snap_probes':True},
                           {'graph_calls':25},{'graph_route_calls':25},{'pair_checks':4},
                           {'max_snap_screen_candidates_per_side':31},{'snap_cache_hits':193},
                           {'snap_screen_rejections':97}):
                def altered(*args,**kwargs):
                    result=original(*args,**kwargs);result['coverage'].update(change);return result
                with patch.object(point,'plan',side_effect=altered):
                    r=svc.dispatch('auto-point-bus',f.request(snap_screening=True))
                self.assertEqual(r['status'],'unavailable',change)
                self.assertFalse(r.get('journeys'))

    def test_source_unavailable_remains_unavailable(self):
        with f.fixture(walking=False) as (svc,_):
            r=svc.dispatch('auto-point-bus',f.request(snap_screening=True))
            self.assertEqual(r['status'],'unavailable');self.assertFalse(r.get('journeys'))
