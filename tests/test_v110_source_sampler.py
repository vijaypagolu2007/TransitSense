"""Controlled bounded observation sampler; no real source/model requests."""
from contextlib import closing
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from io import StringIO
import json
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from scripts import observe_source_health as s
from transitsense import evidence, map_snapshot
from transitsense.gtfs import SCHEMA

NOW = 1798200000
PRIVATE_ROUTE = "PRIVATE-route-sampler"
PRIVATE_TRIP = "PRIVATE-trip-sampler"
OTHER_ROUTE = "PRIVATE-other-route"
OTHER_TRIP = "PRIVATE-other-trip"


def setup(conn):
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO metadata VALUES (?,?)", [
        ("mode", "bus"), ("feed_version", s.PINNED_VERSION), ("sha256", s.PINNED_SHA256)])
    conn.executemany("INSERT INTO routes VALUES (?,?,?)", [
        (PRIVATE_ROUTE, "PRIVATE-route-label", "PRIVATE-route-description"),
        (OTHER_ROUTE, "PRIVATE-route-label-2", "PRIVATE-route-description-2")])
    conn.executemany("INSERT INTO trips VALUES (?,?,?,?,?)", [
        (PRIVATE_TRIP, PRIVATE_ROUTE, "svc", "", 0), (OTHER_TRIP, OTHER_ROUTE, "svc", "", 0)])
    conn.commit()


class Clock:
    def __init__(self):
        self.epoch = NOW
        self.mono = 0
        self.waits = []
    def wall(self):
        return self.epoch
    def monotonic(self):
        return self.mono
    def advance(self, seconds):
        self.epoch += int(seconds)
        self.mono += seconds
    def sleep(self, seconds):
        self.waits.append(seconds)
        self.advance(seconds)


def position(key, stamp, *, route=None, trip=None, lat=17.41234567):
    return {"id": "PRIVATE-position-" + key, "vehicle": {
        "vehicle": {"id": "PRIVATE-vehicle-" + key}, "timestamp": stamp,
        "position": {"latitude": lat, "longitude": 78.51234567},
        "trip": {"routeId": route, "tripId": trip}}}


def envelopes(stamp, version=s.PINNED_VERSION):
    return {
        map_snapshot.BUS_STATUS: {"ok": True, "feed_time": stamp, "generated": stamp,
                                  "static_feed_version": version,
                                  "untrusted_note": "PRIVATE-provider-note"},
        evidence.POSITIONS: {"header": {"timestamp": stamp, "feedVersion": version},
                             "entity": [position("reported", stamp, route=PRIVATE_ROUTE, trip=PRIVATE_TRIP),
                                        position("indexed-trip", stamp, trip=OTHER_TRIP),
                                        position("unknown", stamp),
                                        position("out-of-area", stamp, route=PRIVATE_ROUTE, lat=10.0),
                                        position("stale", stamp-100, route=PRIVATE_ROUTE)]},
        evidence.UPDATES: {"header": {"timestamp": stamp, "feedVersion": version},
                           "entity": [{"id": "PRIVATE-update", "tripUpdate": {
                               "timestamp": stamp, "trip": {"routeId": PRIVATE_ROUTE, "tripId": PRIVATE_TRIP},
                               "vehicle": {"id": "PRIVATE-vehicle-unknown"},
                               "stopTimeUpdate": [{"stopId": "PRIVATE-stop", "departure": {"time": stamp+100}}]}}]}
    }


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        setup(self.conn)
        self.clock = Clock()
        self.calls = []
        self.last_envelopes = None

    def fetch(self, url):
        self.calls.append((url, self.clock.mono))
        if url == map_snapshot.BUS_STATUS:
            self.last_envelopes = envelopes(self.clock.epoch - 2)
        self.clock.advance(1)
        return deepcopy(self.last_envelopes[url])

    def observe(self, samples=1, **kw):
        return s.observe(self.conn, samples, **({"fetcher": self.fetch, "clock": self.clock.wall,
                                                "sleeper": self.clock.sleep, "monotonic": self.clock.monotonic} | kw))

    def assert_private(self, value):
        text = json.dumps(value)
        for secret in ("PRIVATE-", "17.41234567", "78.51234567", '"vehicle_id"', '"trip_id"',
                       '"route_id"', '"stopId"', '"stopTimeUpdate"', '"latitude"', '"longitude"', '"route_catalog"'):
            self.assertNotIn(secret, text)

    def test_three_sources_once_each_and_spacing_from_completion(self):
        report = self.observe(3)
        self.assertEqual(report["source_attempts"], 9)
        self.assertEqual(report["samples_completed"], 3)
        self.assertEqual([url for url,_ in self.calls], [url for _,url in s.SOURCE_PAIRS]*3)
        self.assertEqual(self.clock.waits, [46, 46])
        self.assertEqual([t for _,t in self.calls], [0,1,2,49,50,51,98,99,100])
        records = report["observability"]["records"]
        self.assertEqual([r["completed_at"]-NOW for r in records], [3,52,101])
        for r in records:
            self.assertEqual(r["positions"]["entity_counts"], {"total":5,"invalid_or_deleted":0,
                "fresh":4,"stale":1,"future_dated":0,"missing_or_invalid_timestamp":0})
            self.assertEqual(r["trip_updates"]["state"], "accepted")
            self.assertEqual(r["trip_updates"]["entity_counts"]["fresh"], 1)
            self.assertEqual(r["hyderabad"]["qualifying_observations"], 3)
            self.assertEqual(r["hyderabad"]["route_identity_counts"],
                             {"reported_route":1,"indexed_trip_route":1,"unknown":1})
        self.assertEqual([c["status"] for c in report["observability"]["adjacent_comparisons"]],
                         ["comparable","comparable"])
        self.assert_private(report)

    def test_status_failure_still_attempts_independent_sources_without_retry(self):
        data = envelopes(NOW-2)
        def failed(url):
            self.calls.append(url)
            if url == map_snapshot.BUS_STATUS:
                raise RuntimeError("PRIVATE-network-exception")
            return data[url]
        report = self.observe(fetcher=failed)
        self.assertEqual(self.calls, [url for _,url in s.SOURCE_PAIRS])
        r = report["observability"]["records"][0]
        self.assertEqual(r["provider"]["state"], "unavailable")
        self.assertEqual(r["positions"]["state"], "provider_rejected")
        self.assertEqual(r["trip_updates"]["state"], "provider_rejected")
        self.assertIsNone(r["hyderabad"]["route_identity_counts"])
        self.assertEqual(report["request_outcomes"], [{"status":"unavailable","positions":"returned",
                                                       "trip_updates":"returned"}])
        self.assert_private(report)

    def test_update_failure_does_not_enrich_or_discard_position_identity(self):
        data = envelopes(NOW-2)
        def failed(url):
            self.calls.append(url)
            if url == evidence.UPDATES:
                raise RuntimeError("PRIVATE-update-error")
            return data[url]
        report = self.observe(fetcher=failed)
        self.assertEqual(len(self.calls),3)
        r = report["observability"]["records"][0]
        self.assertEqual(r["trip_updates"]["state"], "unavailable")
        self.assertEqual(r["source_status"], "degraded")
        self.assertEqual(r["hyderabad"]["route_identity_counts"],
                         {"reported_route":1,"indexed_trip_route":1,"unknown":1})
        self.assert_private(report)

    def test_malformed_updates_independent_of_map(self):
        data = envelopes(NOW-2)
        data[evidence.UPDATES]["entity"] = {"PRIVATE":"malformed"}
        report = self.observe(fetcher=lambda url:data[url])
        r = report["observability"]["records"][0]
        self.assertEqual(r["trip_updates"]["state"],"malformed")
        self.assertEqual(r["positions"]["state"],"accepted")
        self.assertEqual(r["source_status"],"degraded")
        self.assert_private(report)

    def test_version_mismatch_keeps_unknown_physical_counts_without_claims(self):
        data = envelopes(NOW-2,version="PRIVATE-wrong-version")
        report = self.observe(fetcher=lambda url:data[url])
        r = report["observability"]["records"][0]
        self.assertEqual(r["positions"]["state"], "version_mismatch")
        self.assertEqual(r["hyderabad"]["route_identity_counts"],
                         {"reported_route":0,"indexed_trip_route":0,"unknown":3})
        self.assert_private(report)

    def test_duplicate_generation_no_delta(self):
        data = envelopes(NOW-2)
        report = self.observe(2, fetcher=lambda url:data[url])
        change = report["observability"]["adjacent_comparisons"][0]
        self.assertEqual(change["status"], "repeated_feed_generation")
        self.assertIsNone(change["delta"])

    def test_clock_rollback_and_short_wait_stop_new_requests(self):
        def backwards(url):
            self.calls.append(url)
            self.clock.epoch -= 1
            return envelopes(NOW-2)[url]
        with self.assertRaises(s.SamplerError):
            self.observe(fetcher=backwards)
        self.assertEqual(len(self.calls),1)
        self.clock=Clock();self.calls.clear()
        with self.assertRaises(s.SamplerError):
            self.observe(2,sleeper=lambda seconds:self.clock.advance(seconds-1))
        self.assertEqual(len(self.calls),3)

    def test_guard_stops_mid_sample(self):
        with self.assertRaises(s.SamplerError):
            self.observe(guard=lambda:len(self.calls)<1)
        self.assertEqual(len(self.calls),1)

    def test_pin_and_sample_budget_rejected_before_fetch(self):
        for value in (0,4,True,1.0):
            with self.assertRaises(s.SamplerError):
                self.observe(value)
        self.conn.execute("UPDATE metadata SET value='PRIVATE-wrong-sha' WHERE key='sha256'")
        with self.assertRaises(s.SamplerError):
            self.observe()
        self.assertEqual(self.calls,[])


class SamplerCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.index = self.root/"bus.sqlite3"
        with closing(sqlite3.connect(self.index)) as conn, conn:
            setup(conn)
        self.calls = []
        self.before = sha256(self.index.read_bytes()).hexdigest()

    def fetch(self,url):
        self.calls.append(url)
        return deepcopy(envelopes(NOW-2)[url])

    def command(self,args):
        out,err=StringIO(),StringIO()
        with patch.object(s,"get_json",side_effect=self.fetch),patch.object(s.time,"time",return_value=NOW),redirect_stdout(out),redirect_stderr(err):
            try:
                code=s.main(args)
            except SystemExit as exc:
                code=exc.code
        return code,out.getvalue(),err.getvalue()

    def test_explicit_live_required_before_any_file_or_fetch(self):
        dest=self.root/"report.json"
        code,out,err=self.command(["--index",str(self.index),"--output",str(dest)])
        self.assertEqual(code,2);self.assertIn("--live",err)
        self.assertEqual(out,"");self.assertFalse(dest.exists());self.assertEqual(self.calls,[])

    def test_cli_output_no_overwrite_and_outside_release(self):
        dest=self.root/"report.json";dest.write_text("keep existing")
        for path in (dest,s.ROOT/"controlled-not-created-report.json"):
            code,out,err=self.command(["--live","--index",str(self.index),"--output",str(path)])
            self.assertEqual(code,1)
            self.assertEqual(out,"")
        self.assertEqual(dest.read_text(),"keep existing")
        self.assertFalse((s.ROOT/"controlled-not-created-report.json").exists())
        self.assertEqual(self.calls,[])

    def test_cli_result_written_once_aggregate_only_index_unchanged(self):
        # Separate the simulated project from the report even with TMP in the repo.
        self.enterContext(patch.object(s, "ROOT", self.root/"project"))
        dest=self.root/"report.json"
        code,out,err=self.command(["--live","--index",str(self.index),"--samples","1","--output",str(dest)])
        self.assertEqual(code,0,err)
        self.assertEqual(json.loads(out),json.loads(dest.read_text()))
        self.assertEqual(self.calls,[url for _,url in s.SOURCE_PAIRS])
        self.assertEqual(sha256(self.index.read_bytes()).hexdigest(),self.before)
        self.assertNotIn("PRIVATE-",out)
        self.assertNotIn(str(self.index),out)
        self.assertNotIn("17.41234567",out)

    def test_cli_source_journal_and_wrong_index_no_requests(self):
        journal=self.index.with_name(self.index.name+"-wal")
        journal.write_bytes(b"controlled writer sentinel")
        code,out,err=self.command(["--live","--index",str(self.index)])
        self.assertEqual(code,1);self.assertEqual(self.calls,[])
        journal.unlink()
        with closing(sqlite3.connect(self.index)) as c, c:
            c.execute("UPDATE metadata SET value='wrong' WHERE key='feed_version'")
        code,out,err=self.command(["--live","--index",str(self.index)])
        self.assertEqual(code,1);self.assertEqual(self.calls,[])


if __name__ == "__main__":
    unittest.main()
