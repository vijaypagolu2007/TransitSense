"""Controlled nearby-walk aggregate evaluation; no provider network."""
import unittest
from scripts.evaluate_walk_to_stops import run

class WalkToStopsControlledTests(unittest.TestCase):
    def test_real_local_api_on_fictional_controls(self):
        r=run();m=r['metrics']
        self.assertEqual(m['scenarios'],8)
        self.assertEqual(m['verified_paths'],1)
        self.assertEqual(m['directed_edge_occurrences'],3)
        self.assertEqual(m['false_paths_in_negative_controls'],0)
        self.assertEqual(m['status_counts'],{'ok':1,'no_supported_paths':5,'unavailable':1,'partial_no_supported_paths':1})
        self.assertEqual(m['external_provider_or_model_calls'],0)
        self.assertEqual(m['automatic_memory_records'],0)
        self.assertEqual(m['raw_point_or_trip_identity_exports'],0)

if __name__=='__main__':unittest.main()
