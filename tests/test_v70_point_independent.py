"""Independent controlled point routing regressions."""
import json
import unittest
from scripts.evaluate_point_bus_auto import run, SCENARIOS


class IndependentV70EvaluationTests(unittest.TestCase):
    def test_controlled_cases_reproducible_and_safe(self):
        a,b=run(),run()
        self.assertEqual(a,b)
        self.assertEqual(a['metrics']['controlled_cases'],len(SCENARIOS))
        self.assertEqual(a['metrics']['mismatches'],0)
        self.assertEqual(a['metrics']['verified_direct_options'],4)
        self.assertEqual(a['metrics']['verified_transfer_options'],2)
        self.assertEqual(a['metrics']['verified_gtfs_legs'],8)
        self.assertEqual(a['metrics']['directed_walk_edge_occurrences'],15)
        self.assertEqual(a['metrics']['exact_stop_zero_walk_endpoints'],3)
        self.assertEqual(a['metrics']['external_provider_requests'],0)
        self.assertEqual(a['metrics']['model_calls'],0)
        self.assertEqual(a['metrics']['memory_writes'],0)
        self.assertNotIn('PRIVATE-',json.dumps(a))

if __name__=='__main__':unittest.main()
