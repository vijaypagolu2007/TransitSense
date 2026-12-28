"""Independent end-to-end synthetic boundary checks for V11 diagnostics."""
from copy import deepcopy
import json
import sqlite3
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import observe_source_health as sampler
from transitsense.source_observability import summarize


class V110IndependentSecurity(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.execute("CREATE TABLE metadata(key,value)")
        self.conn.executemany("INSERT INTO metadata VALUES(?,?)", (
            ("mode","bus"), ("feed_version",sampler.PINNED_VERSION),
            ("sha256",sampler.PINNED_SHA256)))
        self.conn.execute("CREATE TABLE routes(route_id, short_name, long_name)")
        self.conn.execute("INSERT INTO routes VALUES('PRIVATE-ROUTE','PRIVATE-NUMBER','PRIVATE-DESTINATION')")
        self.now = 1798200000
        self.calls = []
        self.raw = {
            "status":{"ok":True,"feed_time":self.now-5,
                      "private":"PRIVATE-STATUS","vehicles":{"PRIVATE-COUNT":20}},
            "positions":{"header":{"timestamp":self.now-5,"feedVersion":sampler.PINNED_VERSION},
                         "entity":[{"id":"PRIVATE-ENTITY","vehicle":{
                             "timestamp":self.now-4,"vehicle":{"id":"PRIVATE-VEHICLE"},
                             "position":{"latitude":17.41678,"longitude":78.54321},
                             "trip":{"routeId":"PRIVATE-ROUTE"},"private_trip":"PRIVATE-TRIP"}}]},
            "trip_updates":{"header":{"timestamp":self.now-5,"feedVersion":sampler.PINNED_VERSION},"entity":[]},
        }

    def fetch(self,url):
        self.calls.append(url)
        return deepcopy(self.raw[dict((url, label) for label,url in sampler.SOURCE_PAIRS)[url]])

    def check(self):
        report=sampler.observe(self.conn,fetcher=self.fetch,clock=lambda:self.now)
        self.assertEqual(self.calls,[u for _,u in sampler.SOURCE_PAIRS])
        encoded=json.dumps(report)
        for secret in ("PRIVATE-", "17.41678","78.54321"):
            self.assertNotIn(secret,encoded)
        return report["observability"]["records"][0]

    def test_production_projection_has_only_aggregate_counts(self):
        result=self.check()
        self.assertEqual(result["positions"]["entity_counts"]["fresh"],1)
        self.assertEqual(result["hyderabad"]["qualifying_observations"],1)
        self.assertEqual(result["hyderabad"]["matched_route_observations"],0)
        self.assertEqual(result["hyderabad"]["other_indexed_route_observations"],1)
        self.assertEqual(result["hyderabad"]["route_identity_counts"]["reported_route"],1)

    def test_legacy_header_coercion_is_not_a_valid_diagnostic_epoch(self):
        for bad in (str(self.now-5)+".0",float(self.now-5),f"{self.now-5}e0"):
            with self.subTest(bad=bad):
                self.calls.clear()
                self.raw["positions"]["header"]["timestamp"]=bad
                result=self.check()
                self.assertEqual(result["positions"]["state"],"malformed")
                self.assertIsNone(result["positions"]["header_age_seconds"])
                self.assertIsNone(result["hyderabad"]["feed_timestamp"])
                self.assertIsNone(result["hyderabad"]["qualifying_observations"])

    def test_duplicate_generation_and_scope_forgery_never_emit_numeric_delta(self):
        before=self.check()
        after=deepcopy(before)
        after["completed_at"]+=1;after["checked_at"]+=1
        after["provider"]["feed_age_seconds"]+=1
        after["positions"]["header_age_seconds"]+=1
        after["trip_updates"]["header_age_seconds"]+=1
        result=summarize([before,after])
        self.assertEqual(result["adjacent_comparisons"][0]["status"],"repeated_feed_generation")
        self.assertIsNone(result["adjacent_comparisons"][0]["delta"])
        for field,value in (("extra_raw","PRIVATE-RAW"),("qualifying_observations",2),("matched_route_observations",True)):
            broken=deepcopy(after);broken["hyderabad"][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                summarize([before,broken])

    def test_cli_optin_and_existing_output_do_not_call_fetcher(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            report=root/"existing.json";report.write_text("keep")
            index=root/"not-opened.sqlite3"
            with patch.object(sampler,"get_json") as getter, redirect_stderr(StringIO()):
                for args in (["--index",str(index)],["--index",str(index),"--live","--output",str(report)]):
                    with self.assertRaises(SystemExit):
                        sampler.main(args)
                getter.assert_not_called()
            self.assertEqual(report.read_text(),"keep")
            self.assertFalse(index.exists())


if __name__=="__main__": unittest.main()
