"""Source-health policy and aggregate-only/no-side-effect regressions."""
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from scripts.evaluate_source_health import NOW, VERSION, SCENARIOS, entity, feed, inputs, run
from transitsense.source_health import canonical_epoch, diagnose, MAX_STATUS_SKEW


class SourceHealthTests(unittest.TestCase):
    def test_fixture_evaluation_complete_reproducible_and_offline(self):
        with patch("transitsense.live.get_json", side_effect=AssertionError("network forbidden")) as network:
            a, b = run(), run()
        self.assertEqual(a,b)
        network.assert_not_called()
        self.assertEqual(a["metrics"]["expected_states_matched"], len(SCENARIOS))
        self.assertEqual(a["metrics"]["external_provider_requests"], 0)
        self.assertEqual(a["metrics"]["model_calls"], 0)
        self.assertEqual(a["metrics"]["memory_writes"], 0)
        self.assertNotIn("PRIVATE-", json.dumps(a))

    def test_timestamp_canonical_bounded_positive_integer_only(self):
        self.assertEqual(canonical_epoch(NOW), NOW)
        self.assertEqual(canonical_epoch(str(NOW)), NOW)
        self.assertEqual(canonical_epoch(253402300799), 253402300799)
        for value in (None, False, True, -1, 0, '0', float(NOW), float('nan'), float('inf'),
                      str(NOW)+'.0', '1e9', '+1', ' 1', '-1', '１２３４５６', 253402300800,
                      '1'*10000, {}, [], b'123'):
            with self.subTest(value=str(value)[:20]): self.assertIsNone(canonical_epoch(value))

    def test_explicit_failed_vs_unrequested_endpoint(self):
        a = diagnose({"ok":True,"feed_time":NOW}, now=NOW, expected_version=VERSION)
        b = diagnose({"ok":True,"feed_time":NOW}, None, now=NOW, expected_version=VERSION)
        self.assertEqual(a["positions"]["state"], "not_requested")
        self.assertEqual(a["status"], "degraded")
        self.assertEqual(b["positions"]["state"], "unavailable")
        self.assertEqual(b["status"], "unavailable")

    def test_invalid_completion_clock_fails_closed(self):
        for now in ('1234', True, None, NOW+0.0, 0, -1, 253402300800):
            with self.subTest(now=now), self.assertRaises(ValueError): diagnose(None, now=now)

    def test_provider_boolean_and_stale_generation(self):
        for status, state in [({"ok":1,"feed_time":NOW},"malformed"),
                              ({"ok":False,"feed_time":NOW},"unhealthy"),
                              ({"ok":True,"feed_time":False},"malformed"),
                              ({"ok":True,"feed_time":NOW,"generated":NOW-91},"stale"),
                              ({"ok":True,"feed_time":NOW,"generated":NOW+31},"future_dated")]:
            with self.subTest(status=status):
                r=diagnose(status,feed([entity()]),now=NOW,expected_version=VERSION)
                self.assertEqual(r["provider"]["state"],state)
                self.assertEqual(r["positions"]["state"],"provider_rejected")
                self.assertIsNone(r["positions"]["entity_counts"])
                self.assertEqual(r["status"],"unavailable")

    def test_header_gate_does_not_promote_fresh_entities_when_header_is_bad(self):
        for stamp, state in [(NOW-91,"stale"),(NOW+31,"future_dated"),(NOW-31,"out_of_sync"),(False,"malformed")]:
            with self.subTest(stamp=stamp):
                out=diagnose({"ok":True,"feed_time":NOW}, feed([entity()], stamp=stamp), now=NOW, expected_version=VERSION)
                self.assertEqual(out["positions"]["state"],state)
                self.assertIsNone(out["positions"]["entity_counts"])
        self.assertEqual(MAX_STATUS_SKEW,30)
        for stamp in (NOW-30,NOW+30):
            out=diagnose({"ok":True,"feed_time":NOW},feed([entity()],stamp=stamp),now=NOW,expected_version=VERSION)
            self.assertEqual(out["positions"]["state"],"accepted")

    def test_entity_freshness_and_exact_accounting(self):
        out=diagnose(**inputs("mixed_entity_ages"))
        self.assertEqual(out["positions"]["entity_counts"],{"total":7,"invalid_or_deleted":3,"fresh":1,"stale":1,"future_dated":1,"missing_or_invalid_timestamp":1})
        b=diagnose(**inputs("freshness_boundary"))
        self.assertEqual(b["positions"]["entity_counts"],{"total":4,"invalid_or_deleted":0,"fresh":2,"stale":1,"future_dated":1,"missing_or_invalid_timestamp":0})
        self.assertEqual(b["trip_updates"]["entity_counts"]["fresh"],1)

    def test_zero_total_or_zero_fresh_not_service_absence(self):
        for name in ("zero_entities","all_entities_old"):
            r=diagnose(**inputs(name))
            self.assertEqual(r["status"],"degraded")
            self.assertEqual(r["positions"]["state"],"accepted")
            self.assertEqual(r["positions"]["entity_counts"]["fresh"],0)
            self.assertIn("service unknown",r["scope_note"])

    def test_source_version_conflict_fails_even_with_matching_header(self):
        r=diagnose(**inputs("status_wrong_version"))
        self.assertFalse(r["provider"]["static_version_match"])
        self.assertTrue(r["positions"]["version_match"])
        self.assertEqual(r["positions"]["state"],"version_mismatch")
        self.assertIsNone(r["positions"]["entity_counts"])

    def test_optional_metadata_safe_allowlist_no_raw_values(self):
        args=inputs("full_fresh")
        args["status"].update({"on_trip":12,"bad_position":2,"stop_time_updates":100001,
                              "newest_fix_age_s":0,"input_time":NOW-12,"newest_fix":NOW-8,
                              "error":"PRIVATE-opaque-secret","arbitrary":"PRIVATE-other",
                              "input_age_s":"PRIVATE-invalid-age","consecutive_failures":True,
                              "on_route":-1,"vehicles":1000000001,"last_ok":"PRIVATE-fake",
                              "feed_written":"yes"})
        before=deepcopy(args); r=diagnose(**args); self.assertEqual(args,before)
        provider=r["provider"]
        self.assertEqual(provider["quality_counters"],{"on_trip":12,"bad_position":2,"stop_time_updates":100001})
        self.assertEqual(provider["reported_ages_seconds"],{"newest_fix_age_s":0})
        self.assertEqual(provider["input_time_age_seconds"],12)
        self.assertEqual(provider["newest_fix_age_seconds"],8)
        self.assertIsNone(provider["last_ok_age_seconds"])
        self.assertIsNone(provider["feed_written"])
        self.assertEqual(provider["optional_fields_rejected"],6)
        self.assertEqual(r["status"],"degraded")
        data=json.dumps(r)
        for value in ('PRIVATE-','17.41999999','78.51999999',VERSION): self.assertNotIn(value,data)

    def test_partial_source_failure_does_not_invalidate_independent_endpoint(self):
        r=diagnose(**inputs("header_wrong_version"))
        self.assertEqual(r["status"],"degraded")
        self.assertIsNone(r["positions"]["entity_counts"])
        self.assertEqual(r["trip_updates"]["entity_counts"]["fresh"],1)


if __name__ == '__main__': unittest.main()
