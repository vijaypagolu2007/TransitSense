"""The documented synthetic evaluator must stay reproducible."""
import unittest

from scripts.evaluate_watch import run


class WatchEvaluationTest(unittest.TestCase):
    def test_controlled_timeline(self):
        metrics = run()["metrics"]
        self.assertEqual(metrics["fresh_exact_disruption_ticks"], 4)
        self.assertEqual(metrics["single_read_baseline_held_disrupted_option"], 3)
        self.assertEqual(metrics["watch_selected_disrupted_option"], 0)
        self.assertEqual(metrics["new_disruption_onsets_seen_at_first_eligible_check"], 2)
        self.assertEqual(metrics["same_route_dated_trip_change_detected"], 1)
        self.assertEqual(metrics["duplicate_events_on_unchanged_ticks"], 0)
        self.assertEqual(metrics["checks_rejected_without_provider_calls_inside_cooldown"], 11)
        self.assertEqual(metrics["false_restoration_claims"], 0)
        self.assertEqual(metrics["automatic_memory_records"], 0)
        self.assertEqual(metrics["model_calls"], 0)
        self.assertLessEqual(metrics["max_source_calls_per_refresh"], 4)


if __name__ == "__main__":
    unittest.main()
