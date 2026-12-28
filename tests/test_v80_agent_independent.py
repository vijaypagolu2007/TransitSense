"""Independent fixture comparison of deterministic and model-selected retrieval."""
import json
import unittest
from scripts.evaluate_commute_agent import run, SCENARIOS


class IndependentV80AgentTests(unittest.TestCase):
    def test_controlled_lanes_agree_without_real_calls_or_writes(self):
        report,repeat=run(),run()
        self.assertEqual(report,repeat)
        m=report['metrics']
        self.assertEqual(m['controlled_cases'],len(SCENARIOS))
        self.assertEqual(m['paired_lane_matches'],4)
        self.assertEqual(m['mismatches'],0)
        self.assertEqual(m['external_provider_requests'],0)
        self.assertEqual(m['model_real_calls'],0)
        self.assertEqual(m['memory_writes'],0)
        self.assertEqual(m['privacy_allowlist_verified_cases'],len(SCENARIOS))
        self.assertNotIn('PRIVATE-',json.dumps(report))


if __name__=='__main__':unittest.main()
