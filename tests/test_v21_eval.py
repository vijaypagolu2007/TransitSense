"""Reproduce fixed-deadline controlled departure advisor evaluation offline."""
import unittest
from scripts.evaluate_departure_advisor import run

class DepartureAdvisorControlledTests(unittest.TestCase):
    def test_actual_local_evaluation(self):
        r=run();m=r['metrics']
        self.assertEqual(m['scenarios'],6)
        self.assertEqual(m['planner_calls'],10)
        self.assertTrue(m['midnight_deadline_preserved'])
        self.assertTrue(m['budget_exhaustion_reported'])
        self.assertTrue(m['mid_search_revision_discarded'])
        self.assertTrue(m['stale_revision_rejected'])
        self.assertEqual(m['external_provider_or_model_calls'],0)
        self.assertEqual(m['automatic_memory_records'],0)
        self.assertEqual(m['fixed_deadline_mismatches'],0)
        self.assertEqual(m['invalid_margin_count'],0)

if __name__=='__main__':unittest.main()
