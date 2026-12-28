"""Reproduce explicit walking-transfer controlled evidence offline."""
import unittest
from scripts.evaluate_walking_transfer import run

class WalkingTransferControlledEvaluationTests(unittest.TestCase):
    def test_actual_local_api(self):
        r=run();m=r['metrics']
        self.assertEqual(m['scenarios'],12)
        self.assertEqual(m['verified_options'],2)
        self.assertEqual(m['negative_control_scenarios'],10)
        self.assertEqual(m['false_options_in_negative_controls'],0)
        self.assertEqual(m['directed_edge_occurrences'],6)
        self.assertEqual(m['external_provider_or_model_calls'],0)
        self.assertEqual(m['automatic_memory_records'],0)
        self.assertEqual(m['raw_identity_exports'],0)

if __name__=='__main__':unittest.main()
