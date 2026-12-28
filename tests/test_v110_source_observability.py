"""Independent V11 source-series safety/aggregate accounting controls."""
from copy import deepcopy
import json
import sqlite3
import unittest
from unittest.mock import patch

from transitsense import map_snapshot, source_health, source_observability as observe
from transitsense.gtfs import SCHEMA

NOW=1_798_200_000
VERSION="PRIVATE-index-version-fixture"
R="PRIVATE-route"
T="PRIVATE-trip"


def pos(key,stamp,route=None,trip=None,lat=17.41999999):
    return {"id":"PRIVATE-entity-"+key,"vehicle":{"position":{"latitude":lat,"longitude":78.51999999},
             "vehicle":{"id":"PRIVATE-vehicle-"+key},"timestamp":stamp,"trip":{"routeId":route,"tripId":trip}}}


class SourceObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.conn=sqlite3.connect(":memory:");self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version",VERSION)])
        self.conn.execute("INSERT INTO routes VALUES (?,?,?)",(R,"PRIVATE-route-label","PRIVATE-route-name"))
        self.conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(T,R,"svc","",0))
        self.external=patch("transitsense.live.get_json",side_effect=AssertionError("Network forbidden"));self.external.start();self.addCleanup(self.external.stop)

    def snapshot(self,offset=0,*,generation=None,rows=None,provider_ok=True,feed_version=VERSION,health_updates=False):
        now=NOW+offset;stamp=now-5 if generation is None else generation
        version=self.conn.execute("SELECT value FROM metadata WHERE key='feed_version'").fetchone()[0]
        if rows is None:rows=[pos("reported",now-5,route=R,trip=T),pos("inferred",now-5,trip=T),pos("unknown",now-5)]
        status={"ok":provider_ok,"feed_time":stamp,"static_feed_version":feed_version,"error":"PRIVATE-provider-string"}
        positions={"header":{"timestamp":stamp,"feedVersion":feed_version},"entity":rows}
        snapshots={map_snapshot.BUS_STATUS:status,map_snapshot.POSITIONS:positions}
        called=[]
        def fetch(url):called.append(url);return deepcopy(snapshots[url])
        m=map_snapshot.snapshot(fetch,now,self.conn,[],clock=lambda:now)
        self.assertEqual(called,[map_snapshot.BUS_STATUS,map_snapshot.POSITIONS] if provider_ok else [map_snapshot.BUS_STATUS])
        if health_updates:
            # Explicit caller-owned same-cache third source diagnostic; no
            # identity fusion and no extra network in the production projection.
            updates={"header":{"timestamp":stamp,"feedVersion":feed_version},"entity":[
                {"id":"PRIVATE-update","tripUpdate":{"timestamp":now-4,"trip":{"tripId":T},"vehicle":{"id":"PRIVATE-update-car"}}}]}
            m["source_health"]=source_health.diagnose(status,positions,updates,now=now,expected_version=version)
        return m,version

    def projected(self,*a,**kw):
        m,v=self.snapshot(*a,**kw)
        return observe.project_snapshot(m,expected_version=v)

    def test_project_actual_map_separates_statewide_and_hyderabad_counts(self):
        rows=[pos("reported",NOW-5,route=R,trip=T),pos("inferred",NOW-5,trip=T),pos("unknown",NOW-5),
              pos("outside",NOW-5,lat=10),pos("stale",NOW-91),pos("dup",NOW-5)]
        rows.append(deepcopy(rows[-1]));rows.append({"isDeleted":True})
        snapshot,version=self.snapshot(rows=rows,health_updates=True);before=deepcopy(snapshot)
        r=observe.project_snapshot(snapshot,expected_version=version,completed_at=NOW+1)
        self.assertEqual(snapshot,before)
        self.assertEqual(r["positions"]["entity_counts"],{"total":8,"invalid_or_deleted":1,"fresh":6,"stale":1,"future_dated":0,"missing_or_invalid_timestamp":0})
        self.assertEqual(r["hyderabad"]["qualifying_observations"],4)
        self.assertEqual(r["hyderabad"]["route_identity_counts"],{"reported_route":1,"indexed_trip_route":1,"unknown":2})
        self.assertEqual(r["trip_updates"]["entity_counts"]["fresh"],1)
        self.assertEqual(r["hyderabad"]["identity_state"],"mixed_identity_coverage")
        serialized=json.dumps(r)
        self.assertNotIn("PRIVATE-",serialized);self.assertNotIn("17.41999999",serialized);self.assertNotIn("78.51999999",serialized)
        self.assertNotIn("route_catalog",serialized);self.assertNotIn("vehicle_id",serialized)

    def test_accepted_forward_delta_and_sparse_unknown(self):
        before=self.projected()
        after=self.projected(40,rows=[pos("unknown",NOW+35)])
        result=observe.summarize([before,after]);change=result["adjacent_comparisons"][0]
        self.assertEqual(change["status"],"comparable")
        self.assertTrue(change["identity_state_changed"])
        self.assertFalse(change["source_state_changed"])
        self.assertEqual(change["delta"]["hyderabad_route_identity_counts"],{"reported_route":-1,"indexed_trip_route":-1,"unknown":0})
        self.assertEqual(change["delta"]["statewide_position_rows"]["fresh"],-2)
        self.assertEqual(result["records"][1]["hyderabad"]["identity_state"],"all_route_unknown")
        self.assertIn("No tracking",result["scope_note"])

    def test_zero_observations_distinct_from_unknown_nonzero(self):
        r=self.projected(rows=[])
        self.assertEqual(r["source_status"],"degraded")
        self.assertEqual(r["hyderabad"]["qualifying_observations"],0)
        self.assertEqual(r["hyderabad"]["identity_state"],"no_qualifying_observations")
        self.assertEqual(r["positions"]["entity_counts"]["total"],0)

    def test_source_unhealthy_and_mismatch_remain_distinct(self):
        a=self.projected()
        b=self.projected(40,provider_ok=False,health_updates=True)
        self.assertEqual(b["provider"]["state"],"unhealthy")
        self.assertEqual(b["positions"]["state"],"provider_rejected")
        self.assertIsNone(b["positions"]["entity_counts"])
        self.assertIsNone(b["hyderabad"]["qualifying_observations"])
        c=self.projected(80,feed_version="PRIVATE-other-source")
        self.assertEqual(c["hyderabad"]["qualifying_observations"],3)
        self.assertEqual(c["hyderabad"]["route_identity_counts"]["unknown"],3)
        self.assertEqual(c["hyderabad"]["identity_state"],"identity_source_incompatible")
        self.assertIsNone(c["positions"]["entity_counts"])
        result=observe.summarize([a,b,c])
        self.assertEqual(result["summary"]["comparison_states"],{"position_source_not_accepted":2})
        for ch in result["adjacent_comparisons"]:
            self.assertIsNone(ch["delta"]);self.assertTrue(ch["source_state_changed"])

    def test_same_provider_generation_never_gets_delta(self):
        a=self.projected()
        b=self.projected(30,generation=NOW-5)
        change=observe.summarize([a,b])["adjacent_comparisons"][0]
        self.assertEqual(change["status"],"repeated_feed_generation")
        self.assertIsNone(change["delta"]);self.assertIsNone(change["identity_state_changed"])

    def test_rollback_and_old_generation_chain_do_not_create_baseline(self):
        a=self.projected()
        b=self.projected(10,generation=NOW-10)
        c=self.projected(20,generation=NOW-7)
        d=self.projected(30,generation=NOW+25)
        e=self.projected(60,generation=NOW+55)
        changes=observe.summarize([a,b,c,d,e])["adjacent_comparisons"]
        self.assertEqual([x["status"] for x in changes],["nonmonotonic_feed_generation","nonmonotonic_feed_generation","previous_generation_not_comparable","comparable"])
        self.assertTrue(all(x["delta"] is None for x in changes[:3]))

    def test_cross_index_scope_change_not_compared(self):
        a=self.projected()
        self.conn.execute("UPDATE metadata SET value=? WHERE key='feed_version'",("PRIVATE-second-index",))
        b=self.projected(30,feed_version="PRIVATE-second-index")
        change=observe.summarize([a,b])["adjacent_comparisons"][0]
        self.assertEqual(change["status"],"index_version_changed")
        self.assertIsNone(change["delta"]);self.assertIsNone(change["source_state_changed"])
        self.assertNotEqual(a["index_version_sha256"],b["index_version_sha256"])

    def test_duplicate_nonmonotonic_completion_and_record_count_rejected(self):
        a=self.projected();b=self.projected(30)
        for values in ([],[a,a],[b,a],[a]*13,"not-a-list",{}):
            with self.subTest(type=type(values),n=len(values)),self.assertRaises(ValueError):observe.summarize(values)
        repeat=deepcopy(a);repeat["completed_at"]+=1
        with self.assertRaises(ValueError):observe.summarize([a,repeat])
        series=[self.projected(i*10) for i in range(12)]
        self.assertEqual(observe.summarize(series)["samples"],12)

    def test_forged_counts_and_unknown_record_fields_rejected(self):
        a=self.projected()
        for field,bad in (("qualifying_observations",True),("qualifying_observations",9999),("identity_state","service_restored"),("route_identity_counts",{"unknown":3})):
            r=deepcopy(a);r["hyderabad"][field]=bad
            with self.subTest(field=field),self.assertRaises(ValueError):observe.summarize([r])
        r=deepcopy(a);r["positions"]["entity_counts"]["total"]+=1
        with self.assertRaises(ValueError):observe.summarize([r])
        r=deepcopy(a);r["provider"]["arbitrary"]="PRIVATE-secret"
        with self.assertRaises(ValueError):observe.summarize([r])
        r=deepcopy(a);r["positions"]["version_match"]=False
        with self.assertRaises(ValueError):observe.summarize([r])

    def test_project_invalid_clock_version_or_raw_map_counter_rejected(self):
        m,v=self.snapshot()
        for completed in (NOW-1,NOW+91,True,float(NOW)):
            with self.subTest(completed=completed),self.assertRaises(ValueError):observe.project_snapshot(m,expected_version=v,completed_at=completed)
        with self.assertRaises(ValueError):observe.project_snapshot(m,expected_version="bad\nversion")
        r=deepcopy(m);r["unknown_route_count"]=9999
        with self.assertRaises(ValueError):observe.project_snapshot(r,expected_version=v)
        r=deepcopy(m);r["source_health"]["checked_at"]-=1
        with self.assertRaises(ValueError):observe.project_snapshot(r,expected_version=v)
        with self.assertRaises(ValueError):observe.project_snapshot(m,expected_version="different")

    def test_rejected_legacy_numeric_header_does_not_leak_or_abort(self):
        status={"ok":True,"feed_time":NOW-5}
        for bad in (float(NOW-5),str(NOW-5)+".0",f"{NOW-5}e0"):
            positions={"header":{"timestamp":bad,"feedVersion":VERSION},"entity":[pos("private",NOW-5,route=R,trip=T)]}
            raw=map_snapshot.snapshot(lambda url:{map_snapshot.BUS_STATUS:status,map_snapshot.POSITIONS:positions}[url],
                                      NOW,self.conn,[],clock=lambda:NOW)
            self.assertEqual(raw["status"],"stale_or_unavailable")
            self.assertEqual(raw["source_health"]["positions"]["state"],"malformed")
            self.assertIsNotNone(raw["feed_timestamp"]) # permissive legacy parse artifact
            safe=observe.project_snapshot(raw,expected_version=VERSION)
            self.assertIsNone(safe["hyderabad"]["feed_timestamp"])
            self.assertIsNone(safe["hyderabad"]["version_match"])
            self.assertIsNone(safe["hyderabad"]["qualifying_observations"])
            self.assertEqual(safe["positions"]["state"],"malformed")
        fresh=self.projected()
        r=deepcopy(fresh);r["hyderabad"]["feed_timestamp"]-=1
        with self.assertRaises(ValueError):observe.summarize([r])

    def test_reproducible_and_no_mutation(self):
        rows=[self.projected(),self.projected(30,health_updates=True)]
        before=deepcopy(rows)
        self.assertEqual(observe.summarize(rows),observe.summarize(rows))
        self.assertEqual(rows,before)


if __name__=="__main__":unittest.main()
