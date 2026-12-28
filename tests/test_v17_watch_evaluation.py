"""The documented fictional saved bus-transfer watch benchmark stays runnable."""
import unittest
from scripts.evaluate_bus_watch import run

class SavedBusWatchEvaluation(unittest.TestCase):
    def test_exact_leg_reports_and_scope_lifecycle(self):
        r=run();m=r["metrics"]
        self.assertEqual(r["external_provider_calls"],0)
        self.assertEqual(r["model_calls"],0)
        self.assertEqual(m["watch_ticks"],13)
        self.assertEqual(m["fresh_exact_disruption_ticks"],4)
        self.assertEqual(m["manual_initial_held_disrupted_transfer"],4)
        self.assertEqual(m["watch_selected_disrupted_transfer"],0)
        self.assertEqual(m["new_disruption_onsets_detected"],2)
        self.assertEqual(m["changed_disrupted_leg_detected"],1)
        self.assertEqual(m["duplicate_unchanged_events"],0)
        self.assertEqual(m["stale_mismatch_unknown_false_disruptions"],0)
        self.assertEqual(m["incomparable_source_scope_changes"],1)
        self.assertEqual(m["early_polls_rejected_without_fixture_calls"],13)
        self.assertLessEqual(m["max_fixture_source_calls_per_refresh"],2)
        self.assertTrue(m["old_watch_after_revision_ended"])
        self.assertTrue(m["stopped_watch_ended"])
        self.assertEqual(m["automatic_history_records"],0)
        self.assertEqual(m["metro_index_requests"],0)
        self.assertEqual(m["false_restoration_claims"],0)
        self.assertEqual(m["verified_live_transfers"],0)

if __name__=="__main__":
    unittest.main()
