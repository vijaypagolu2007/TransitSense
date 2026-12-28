"""Local point commute memory: explicit, bounded, privacy-preserving writes."""
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from transitsense import memory
from transitsense.commutes import save_commute, get_commute
from transitsense.point_commutes import (
    save_point_commute, get_point_commute, list_point_commutes, forget_point_commute,
    record_point_observation, history_point_observations, get_point_observation,
    sanitize_point_summary,
)

ORIGIN = {"lat":17.41,"lon":78.44,"name":"Origin"}
DEST = {"lat":17.45,"lon":78.49,"name":"Destination"}
HASH = "a"*64
GRAPH = "b"*64


def summary(**overrides):
    value = {"decision_state":"route_observed","recommendation":"mixed",
             "route_ids":["BUS_280","METRO:RED"],"modes":["bus","metro"],
             "deadline_status":"within_schedule_only",
             "evidence_statuses":["route_observed","no_relevant_advisory_observed"],
             "feed_sha256":{"bus":HASH,"metro":"c"*64},
             "walk_graph_sha256":GRAPH,"source_timestamps":{"vehicle_positions":1000},
             "counts":{"matched_buses":2,"candidate_count":3},
             "scope_key":"d"*64}
    value.update(overrides)
    return value


class PointCommuteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"nested"/"memory.sqlite3"

    def save(self, name="college", **changes):
        args={"origin":ORIGIN,"destination":DEST,"depart_time":"08:10","arrive_by":"09:00"}
        args.update(changes)
        return save_point_commute(self.db,name,**args)

    def remember(self, ts=1010, value=None, revision=None, name="college"):
        return record_point_observation(self.db,name,value if value is not None else summary(),ts,revision)

    def test_missing_db_reads_and_unrecorded_actions_do_not_initialize(self):
        self.assertIsNone(get_point_commute(self.db,"college"))
        self.assertEqual(list_point_commutes(self.db),[])
        self.assertEqual(history_point_observations(self.db,"college"),[])
        self.assertIsNone(get_point_observation(self.db,"college"))
        self.assertFalse(forget_point_commute(self.db,"college"))
        self.assertFalse(self.remember()["recorded"])
        self.assertFalse(self.db.exists())
        self.assertFalse(self.db.parent.exists())

    def test_legacy_existing_database_reads_do_not_migrate(self):
        with closing(memory.connect(self.db)) as conn:
            memory.save(conn,"old","legacy")
        before=self.db.read_bytes()
        self.assertEqual(list_point_commutes(self.db),[])
        self.assertIsNone(get_point_commute(self.db,"old"))
        self.assertEqual(history_point_observations(self.db,"old"),[])
        self.assertFalse(forget_point_commute(self.db,"old"))
        self.assertFalse(self.remember(name="old")["recorded"])
        self.assertEqual(self.db.read_bytes(),before)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(tables,{"journeys","obs","history"})

    def test_explicit_prefs_and_separate_namespaces(self):
        exact=save_commute(self.db,"college","bus","A","B")
        profile=self.save()
        self.assertEqual(profile["mode"],"multimodal")
        self.assertEqual(profile["origin"],ORIGIN)
        self.assertEqual(profile["destination"],DEST)
        self.assertRegex(profile["revision"],r"^[0-9a-f]{32}$")
        self.assertEqual(get_point_commute(self.db,"college"),profile)
        self.assertEqual(get_commute(self.db,"college"),exact)
        self.assertEqual(self.save(),profile)
        other=self.save("A evening",depart_time="23:50",arrive_by="00:30")
        self.assertEqual(list_point_commutes(self.db),[other,profile])
        before=self.db.read_bytes()
        self.assertEqual(get_point_commute(self.db,"college"),profile)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertTrue(forget_point_commute(self.db,"college"))
        self.assertEqual(get_commute(self.db,"college"),exact)

    def test_revision_cascade_and_recreate(self):
        saved=self.save()
        self.assertTrue(self.remember(revision=saved["revision"])["recorded"])
        self.assertEqual(self.save(),saved)
        self.assertEqual(len(history_point_observations(self.db,"college")),1)
        changed=self.save(arrive_by="09:30")
        self.assertNotEqual(changed["revision"],saved["revision"])
        self.assertEqual(history_point_observations(self.db,"college"),[])
        self.assertFalse(self.remember(1020,revision=saved["revision"])["recorded"])
        self.assertTrue(self.remember(1020,revision=changed["revision"])["recorded"])
        self.assertTrue(forget_point_commute(self.db,"college"))
        self.assertEqual(history_point_observations(self.db,"college"),[])
        recreated=self.save()
        self.assertNotEqual(recreated["revision"],changed["revision"])
        self.assertFalse(self.remember(1030,revision=changed["revision"])["recorded"])
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM point_commute_history").fetchone()[0],0)

    def test_validation_before_database_writes(self):
        for name in (None,"","  ","x"*101,"foo\nbar","<img>"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.save(name)
        for origin in (None,[],{"lat":90,"lon":78.5},{"lat":True,"lon":78.5},
                       {"lat":float("nan"),"lon":78.5},{"lat":17.4,"lon":float("inf")},
                       {"lat":17.4,"lon":78.5,"name":"foo\x00"},{"lat":17.4,"lon":78.5,"name":7}):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                self.save(origin=origin)
        for changes in ({"destination":ORIGIN},{"depart_time":"8:10"},{"arrive_by":"24:01"},
                        {"depart_time":True},{"arrive_by":""}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.save(**changes)
        for bad in (True,0,21,"10"):
            with self.assertRaises(ValueError):
                history_point_observations(self.db,"college",bad)
        self.assertFalse(self.db.exists())

    def test_privacy_allowlist_and_no_historical_etas(self):
        saved=self.save(origin={**ORIGIN,"provider":"discard","raw_gps":[17.4,78.4]})
        self.assertEqual(saved["origin"],ORIGIN)
        hostile=summary(vehicle_id="private-vehicle",trip_id="private-trip",matched_gps=[17.4,78.4],
                        raw_notice="private provider output",model_answer="private model output",
                        path=[ORIGIN,DEST],scheduled_arrival_latest="2026-12-25T09:00:00+05:30",
                        counts={"matched_buses":2,"private_vehicle":"hidden"},
                        source_timestamps={"vehicle_positions":1000,"private_source":999},
                        feed_sha256={"bus":HASH,"metro":"c"*64,"private_source":"e"*64})
        self.assertTrue(self.remember(value=hostile)["recorded"])
        observed=get_point_observation(self.db,"college")
        self.assertEqual(observed["summary"],sanitize_point_summary(hostile,1010))
        self.assertEqual(observed["checked_at"],1010)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            text=conn.execute("SELECT summary FROM point_commute_history").fetchone()[0]
        for secret in ("private-vehicle","private-trip","private provider output","private model output",
                       "raw_notice","model_answer","path","scheduled_arrival_latest",
                       "2026-12-25","private_source","17.4","78.4","latitude"):
            self.assertNotIn(secret,text)
        stored=json.loads(text)
        self.assertEqual(stored["counts"],{"matched_buses":2})
        self.assertEqual(stored["source_timestamps"],{"vehicle_positions":1000})

    def test_fail_closed_invalid_summary(self):
        self.save()
        before=self.db.read_bytes()
        tests=[{"decision_state":"prompt injection"},{"recommendation":"walk"},
               {"modes":["metro","metro"]},{"route_ids":["private trip","M"]},
               {"route_ids":["A"]},{"evidence_statuses":["free text"]},
               {"deadline_status":"guaranteed_arrival"},{"counts":{"matched_buses":True}},
               {"counts":{"matched_buses":-1}},{"feed_sha256":{"bus":"foo"}},
               {"walk_graph_sha256":"invalid"},{"source_timestamps":{"vehicle_positions":1011}},
               {"source_timestamps":{"vehicle_positions":True}},{"scope_key":"private scope"}]
        for values in tests:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self.remember(value=summary(**values))
        self.assertEqual(history_point_observations(self.db,"college"),[])
        self.assertEqual(self.db.read_bytes(),before)

    def test_monotonic_bounded_and_unchanged_history(self):
        self.save()
        first=self.remember(1010)
        self.assertTrue(first["changed"])
        repeated=self.remember(1010)
        self.assertFalse(repeated["recorded"])
        self.assertFalse(self.remember(1009)["recorded"])
        second=self.remember(1011,value=summary(counts={"matched_buses":3}))
        self.assertTrue(second["recorded"])
        self.assertFalse(second["changed"])
        self.assertEqual(first["recommendation_signature"],second["recommendation_signature"])
        changed=self.remember(1012,value=summary(decision_state="alternative_recommended"))
        self.assertTrue(changed["changed"])
        for ts in range(1013,1040):
            self.assertTrue(self.remember(ts)["recorded"])
        rows=history_point_observations(self.db,"college",20)
        self.assertEqual(len(rows),20)
        self.assertEqual([r["checked_at"] for r in rows],list(range(1039,1019,-1)))
        self.assertEqual(len(history_point_observations(self.db,"college")),10)

    def test_scope_changes_and_no_candidate(self):
        self.save()
        self.remember()
        changed=self.remember(1020,value=summary(feed_sha256={"bus":"e"*64,"metro":"c"*64}))
        self.assertTrue(changed["scope_changed"])
        self.assertTrue(changed["changed"])
        report={"decision_state":"no_supported_journey","recommendation":"none",
                "route_ids":[],"modes":[],"deadline_status":"unknown"}
        self.assertTrue(self.remember(1030,value=report)["recorded"])
        self.assertEqual(get_point_observation(self.db,"college")["summary"]["recommendation"],"none")

    def test_policy_and_storage_allowlists_remain_identical(self):
        from transitsense import point_commutes as storage, point_decisions as policy
        for memory_field, policy_field in (
            ("DECISION_STATES", "STATES"), ("DEADLINE_STATES", "DEADLINES"),
            ("EVIDENCE_STATES", "EVIDENCE_STATES"), ("COUNT_FIELDS", "COUNT_KEYS"),
            ("STAMP_FIELDS", "SOURCE_KEYS"),
        ):
            with self.subTest(field=memory_field):
                self.assertEqual(set(getattr(storage,memory_field)),set(getattr(policy,policy_field)))

    def test_metro_no_service_advisory_history_is_distinct_from_cancellation(self):
        saved=self.save()
        alternative=summary(decision_state="alternative_due_to_advisory",
                            recommendation="bus",route_ids=["BUS_280"],modes=["bus"],
                            evidence_statuses=["metro_no_service_advisory","route_observed"],
                            counts={"advisory_no_service_candidates":2,"confirmed_disruption_legs":0})
        self.assertTrue(self.remember(value=alternative,revision=saved["revision"])["recorded"])
        row=get_point_observation(self.db,"college")
        self.assertEqual(row["summary"]["counts"]["advisory_no_service_candidates"],2)
        self.assertEqual(row["summary"]["counts"]["confirmed_disruption_legs"],0)
        self.assertEqual(row["summary"]["decision_state"],"alternative_due_to_advisory")
        unavailable=summary(decision_state="metro_no_service_advisory_no_feasible_alternative",
                            recommendation="none",route_ids=[],modes=[],
                            evidence_statuses=["metro_no_service_advisory"],
                            counts={"advisory_no_service_candidates":2,"confirmed_disruption_legs":0})
        self.assertTrue(self.remember(1020,value=unavailable,revision=saved["revision"])["recorded"])
        rows=history_point_observations(self.db,"college")
        self.assertEqual(rows[0]["summary"]["decision_state"],
                         "metro_no_service_advisory_no_feasible_alternative")
        self.assertEqual(rows[0]["summary"]["recommendation"],"none")
        self.assertEqual(rows[0]["summary"]["counts"]["advisory_no_service_candidates"],2)
        self.assertEqual(rows[0]["summary"]["counts"]["confirmed_disruption_legs"],0)
        self.assertNotEqual(rows[0]["recommendation_signature"],rows[1]["recommendation_signature"])

    def test_concurrent_monotonic_remember_and_revisions(self):
        saved=self.save()
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda ts:self.remember(ts,revision=saved["revision"]),range(1010,1050)))
        rows=history_point_observations(self.db,"college",20)
        timestamps=[r["checked_at"] for r in rows]
        self.assertEqual(timestamps,sorted(set(timestamps),reverse=True))
        self.assertEqual(timestamps[0],1049)
        self.assertLessEqual(len(timestamps),20)
        changed=self.save(depart_time="08:30")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda ts:self.remember(ts,revision=saved["revision"]),range(1050,1060)))
        self.assertFalse(any(r["recorded"] for r in results))
        self.assertEqual(history_point_observations(self.db,"college"),[])
        self.assertTrue(self.remember(1060,revision=changed["revision"])["recorded"])

    def test_tampered_history_is_never_returned(self):
        self.save()
        self.remember()
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE point_commute_history SET summary=?",('{"raw_coords":[17.5,78.5]}',))
        self.assertEqual(history_point_observations(self.db,"college"),[])
        self.assertTrue(self.remember(1020)["recorded"])
        self.assertEqual(len(history_point_observations(self.db,"college")),1)


if __name__=="__main__":
    unittest.main()
