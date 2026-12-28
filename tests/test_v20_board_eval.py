"""Exercise all controlled board scenarios using production local API."""
import unittest
from scripts.evaluate_live_board import run, SCENARIOS

class ControlledLiveBoardEvaluationTests(unittest.TestCase):
    def test_actual_board_overlay_matches_predeclared_cases(self):
        report=run(); metrics=report['metrics']
        self.assertEqual(metrics['scenarios'],len(SCENARIOS))
        self.assertEqual(metrics['static_rows_unchanged_scenarios'],len(SCENARIOS))
        self.assertEqual(metrics['row_status_counts']['provider_departure_estimate'],6)
        self.assertEqual(metrics['row_status_counts']['provider_cancellation_reported'],1)
        self.assertEqual(metrics['row_status_counts']['provider_board_stop_skipped_reported'],2)
        self.assertEqual(metrics['fixture_source_calls'],2*len(SCENARIOS))
        self.assertEqual(metrics['external_provider_requests'],0)
        self.assertEqual(metrics['model_calls'],0)
        self.assertEqual(metrics['automatic_memory_records'],0)
        self.assertEqual(metrics['additional_cached_repeat_calls'],0)

if __name__=='__main__':unittest.main()
