"""Reproduce synthetic fixed exact-stop automatic walking transfer evaluation."""
import unittest
from scripts.evaluate_auto_walking_transfer import run,SYNTHETIC_CASES

class AutoWalkingTransferControlledTests(unittest.TestCase):
    def test_real_console_fictional_schedule(self):
        r=run();m=r['metrics']
        self.assertEqual(m['cases'],len(SYNTHETIC_CASES))
        self.assertEqual(m['auto_verified_walking_options'],4)
        self.assertEqual(m['negative_walking_scenarios'],len(SYNTHETIC_CASES)-4)
        self.assertEqual(m['false_walking_options_in_negative_controls'],0)
        self.assertEqual(m['external_provider_or_model_calls'],0)
        self.assertEqual(m['automatic_memory_records'],0)
        self.assertEqual(m['raw_identity_exports'],0)

if __name__=='__main__':unittest.main()
