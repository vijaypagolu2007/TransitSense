"""Independent controlled automatic-decision/memory report; no real providers."""
import unittest
from scripts.evaluate_auto_decision import run

class AutomaticDecisionControlledEvaluationTests(unittest.TestCase):
    def test_live_matching_and_scoped_memory(self):
        r=run();m=r['metrics']
        self.assertEqual(m['decision_cases'],23)
        self.assertEqual(m['memory_cases'],14)
        self.assertEqual(m['eligible_disruption_with_schedule_fit_alternative'],5)
        self.assertEqual(m['frozen_schedule_retained_disrupted_with_alternative'],5)
        self.assertEqual(m['decision_retained_disrupted_with_alternative'],0)
        self.assertEqual(m['all_fresh_adverse_cases'],7)
        self.assertEqual(m['decision_recommended_disrupted_any'],0)
        self.assertEqual(m['negative_source_or_association_controls'],13)
        self.assertEqual(m['false_disruptions_in_negative_controls'],0)
        self.assertEqual(m['decision_fixture_requests'],40)
        self.assertEqual(m['memory_fixture_requests'],10)
        self.assertEqual(m['external_provider_requests'],0)
        self.assertEqual(m['model_calls'],0)
        self.assertEqual(m['automatic_history_records'],0)

if __name__=='__main__':unittest.main()
