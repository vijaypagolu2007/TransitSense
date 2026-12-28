"""Independent multi-candidate LiveEvidence audit (fixed fixtures, no network)."""
import copy
import json
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from transitsense.agent import _safe_live
from transitsense.evidence import LiveEvidence, POSITIONS, UPDATES, METRO_STATUS, METRO_ALERTS
from transitsense.gtfs import SCHEMA

IST=timezone(timedelta(hours=5,minutes=30))
NOW=int(datetime(2026,12,25,12,tzinfo=IST).timestamp())
VERSION="fixture-v2"
BUS_HASH="a"*64
METRO_HASH="b"*64


def _index(mode,digest):
    c=sqlite3.connect(":memory:")
    c.executescript(SCHEMA)
    c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode",mode),("feed_version",VERSION),("sha256",digest)])
    c.executemany("INSERT INTO stops VALUES(?,?,?,?,?,?)",
                  [("A","A",17.4,78.4,None,0),("B","B",17.5,78.5,None,0)])
    c.execute("INSERT INTO routes VALUES('R','R','Test')")
    c.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261201','20261231')")
    for trip,dep in [("T1",43800),("T2",44400)]:
        c.execute("INSERT INTO trips VALUES(?,?,?,?,?)",(trip,"R","S","B",0))
        c.executemany("INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)",
                      [(trip,1,"A",dep,dep,1,0,0),(trip,2,"B",dep+600,dep+600,1,0,0)])
    return c


def _itinerary(mode,trip="T1"):
    dep=10 if trip=="T1" else 20
    return {"legs":[{"trip_id":trip,"route_id":"R","direction_id":0,"from_stop_id":"A","to_stop_id":"B",
                     "from_sequence":1,"to_sequence":2,"service_date":"2026-12-25",
                     "departure":f"2026-12-25T12:{dep:02}:00+05:30",
                     "arrival":f"2026-12-25T12:{dep+10:02}:00+05:30"}],
            "evidence":{"mode":mode,"feed_version":VERSION,"sha256":BUS_HASH if mode=="bus" else METRO_HASH}}


def _snapshot(items,version=VERSION,stamp=NOW-5):
    return {"header":{"timestamp":str(stamp),"incrementality":"FULL_DATASET","feedVersion":version},"entity":items}


def _descriptor(trip,relationship=None):
    value={"routeId":"R","tripId":trip,"startDate":"20261225",
           "startTime":"12:10:00" if trip=="T1" else "12:20:00","directionId":0}
    if relationship:value["scheduleRelationship"]=relationship
    return value


def _position(trip):
    return {"id":"PRIVATE-POS-"+trip,"vehicle":{"vehicle":{"id":"PRIVATE-VEH-"+trip},
            "position":{"latitude":17.412345,"longitude":78.512345},"timestamp":NOW-5,"trip":_descriptor(trip)}}


def _update(trip,relationship=None,skip=False):
    start=NOW+(600 if trip=="T1" else 1200)
    end=start+600
    return {"id":"PRIVATE-UPD-"+trip,"tripUpdate":{"vehicle":{"id":"PRIVATE-VEH-"+trip},"timestamp":NOW-4,
        "trip":_descriptor(trip,relationship),"stopTimeUpdate":[
            {"stopSequence":1,"stopId":"A","departure":{"time":start}},
            {"stopSequence":2,"stopId":"B","arrival":{"time":end},**({"scheduleRelationship":"SKIPPED"} if skip else {})}]}}


def _metro_status(items):
    return {"network":"hyderabad","ok":True,"feed_time":NOW-5,
            "sources":[{"ok":True,"fetched_at":NOW-5}],"alerts":len(items)}


class PointCandidateEvidenceAudit(unittest.TestCase):
    def setUp(self):
        self.bus=_index("bus",BUS_HASH); self.addCleanup(self.bus.close)
        self.metro=_index("metro",METRO_HASH); self.addCleanup(self.metro.close)
        self.calls=[];self.now=NOW

    def checker(self,payloads):
        def get(url):
            self.calls.append(url)
            item=payloads[url]
            if isinstance(item,Exception):raise item
            return item
        return LiveEvidence(get,lambda:self.now)

    def test_three_candidates_share_four_source_requests_and_no_raw_provider_fields(self):
        alerts=[{"id":"PRIVATE-ALERT","alert":{"effect":"NO_SERVICE","informedEntity":[{"routeId":"R"}],
                 "activePeriod":[{"start":NOW+10,"end":NOW+7200}],
                 "headerText":{"translation":[{"text":"PRIVATE-HEADER"}]}}}]
        e=self.checker({POSITIONS:_snapshot([_position("T1"),_position("T2")]),
                        UPDATES:_snapshot([_update("T1","CANCELED"),_update("T2")]),
                        METRO_STATUS:_metro_status(alerts),METRO_ALERTS:_snapshot(alerts)})
        journeys=[_itinerary("bus","T1"),_itinerary("bus","T2"),_itinerary("metro","T1")]
        before=copy.deepcopy(journeys)
        modes=["bus","bus","metro"]; conns=[self.bus,self.bus,self.metro]
        rows=[_safe_live(e.check(mode,j,conn)) for mode,j,conn in zip(modes,journeys,conns)]
        self.assertEqual(self.calls,[POSITIONS,UPDATES,METRO_STATUS,METRO_ALERTS])
        self.assertEqual(journeys,before)
        self.assertEqual(rows[0]["status"],"provider_cancellation_reported")
        self.assertIsNone(rows[0]["legs"][0]["board_prediction"])
        self.assertEqual(rows[1]["status"],"leg_prediction_available")
        self.assertEqual(rows[1]["legs"][0]["board_prediction"],NOW+1200)
        self.assertEqual(rows[2]["status"],"relevant_advisory_observed")
        self.assertEqual(rows[2]["legs"][0]["effect_counts"],{"NO_SERVICE":1})
        data=json.dumps(rows)
        for token in ("PRIVATE-","17.412345","78.512345","tripId","trip_id"):
            self.assertNotIn(token,data)

    def test_exact_skipped_stop_not_all_same_route_candidates(self):
        checker=self.checker({POSITIONS:_snapshot([_position("T1"),_position("T2")]),
                              UPDATES:_snapshot([_update("T1",skip=True),_update("T2")])})
        self.assertEqual(checker.check("bus",_itinerary("bus","T1"),self.bus)["status"],"provider_stop_skipped_reported")
        self.assertEqual(checker.check("bus",_itinerary("bus","T2"),self.bus)["status"],"leg_prediction_available")
        self.assertEqual(self.calls,[POSITIONS,UPDATES])

    def test_static_hash_version_trip_route_mismatch_no_fetch(self):
        checker=self.checker({})
        for mutate in (lambda j:j["evidence"].update(sha256="c"*64),
                       lambda j:j["evidence"].update(feed_version="different"),
                       lambda j:j["legs"][0].update(trip_id="INVALID"),
                       lambda j:j["legs"][0].update(route_id="INVALID"),
                       lambda j:j["legs"][0].update(to_sequence=99)):
            j=_itinerary("bus");mutate(j)
            self.assertEqual(checker.check("bus",j,self.bus)["status"],"invalid_index_or_itinerary")
        self.assertEqual(self.calls,[])

    def test_cached_source_can_age_out_between_candidates_without_refetch(self):
        checker=self.checker({POSITIONS:_snapshot([_position("T1"),_position("T2")]),UPDATES:_snapshot([_update("T1"),_update("T2")])})
        self.assertEqual(checker.check("bus",_itinerary("bus","T1"),self.bus)["status"],"leg_prediction_available")
        self.now+=120
        expired=checker.check("bus",_itinerary("bus","T2"),self.bus)
        self.assertEqual(expired["status"],"unknown_source")
        self.assertIsNone(expired["legs"][0]["matched_buses"])
        self.assertEqual(self.calls,[POSITIONS,UPDATES])

    def test_fresh_route_association_no_exact_trip_predictions_if_updates_mismatch(self):
        checker=self.checker({POSITIONS:_snapshot([_position("T1")]),UPDATES:_snapshot([_update("T1")],version="wrong")})
        result=checker.check("bus",_itinerary("bus","T1"),self.bus)
        self.assertEqual(result["status"],"route_observed")
        self.assertEqual(result["legs"][0]["matched_buses"],1)
        self.assertIsNone(result["legs"][0]["board_prediction"])
        self.assertEqual(result["source_details"]["trip_updates"]["version_matches"],False)

    def test_incomplete_metro_health_and_nonauthoritative_absence(self):
        empty=[]
        bad={**_metro_status(empty),"sources":[{"ok":False,"fetched_at":NOW-5}]}
        checker=self.checker({METRO_STATUS:bad,METRO_ALERTS:_snapshot(empty)})
        self.assertEqual(checker.check("metro",_itinerary("metro"),self.metro)["status"],"unknown_upstream_freshness")
        checker=self.checker({METRO_STATUS:_metro_status(empty),METRO_ALERTS:_snapshot(empty)})
        row=checker.check("metro",_itinerary("metro"),self.metro)
        self.assertEqual(row["status"],"no_relevant_advisory_observed")
        self.assertIn("not independently verified",row["legs"][0]["reason"])

    def point_candidate(self,mode,trip,arrival):
        j=_itinerary(mode,trip)
        j["legs"][0].update(mode=mode,timing_basis="schedule")
        j["arrival"]=arrival;j["arrival_window"]=[arrival,arrival]
        j["evidence"]={mode:j["evidence"]}
        return j

    def point_wrapper(self,checker,candidate,index,conn):
        from transitsense.point_decisions import static_leg_key
        leg=candidate["legs"][0];mode=leg["mode"]
        evidence=checker.check(mode,{"legs":[leg],"evidence":candidate["evidence"][mode]},conn)
        return {"candidate_index":index,"leg_index":0,"mode":mode,"route_id":leg["route_id"],
                "static_leg_key":static_leg_key(leg),"evidence":_safe_live(evidence)}

    def test_point_policy_exact_cancellation_switches_only_matching_candidate(self):
        from transitsense.point_decisions import assess_point
        a=self.point_candidate("bus","T1","2026-12-25T12:25:00+05:30")
        b=self.point_candidate("bus","T2","2026-12-25T12:35:00+05:30")
        plan={"journeys":[a,b],"evidence":a["evidence"]}
        checker=self.checker({POSITIONS:_snapshot([_position("T1"),_position("T2")]),
                              UPDATES:_snapshot([_update("T1","CANCELED"),_update("T2")])})
        rows=[self.point_wrapper(checker,a,0,self.bus),self.point_wrapper(checker,b,1,self.bus)]
        verdict=assess_point(plan,rows,"2026-12-25T12:40:00+05:30",checked_at=NOW)
        self.assertEqual(verdict["schedule_best_index"],0)
        self.assertEqual(verdict["recommended_index"],1)
        self.assertTrue(verdict["candidate_assessments"][0]["disrupted"])
        self.assertFalse(verdict["candidate_assessments"][1]["disrupted"])
        # Same route, different trip: moving the canceled annotation to another
        # candidate slot cannot turn it into a trip-specific disruption.
        swapped={**rows[0],"candidate_index":1}
        wrong=assess_point(plan,[swapped],checked_at=NOW)
        self.assertFalse(wrong["candidate_assessments"][1]["disrupted"])
        self.assertEqual(wrong["candidate_assessments"][1]["leg_evidence"][0]["status"],"invalid_or_mismatched")
        duplicated=assess_point(plan,[rows[0],rows[0],rows[1]],checked_at=NOW)
        self.assertFalse(duplicated["candidate_assessments"][0]["disrupted"])

    def test_point_policy_rejects_missing_metadata_and_contradictory_version(self):
        from transitsense.point_decisions import assess_point
        a=self.point_candidate("bus","T1","2026-12-25T12:25:00+05:30")
        checker=self.checker({POSITIONS:_snapshot([_position("T1")]),UPDATES:_snapshot([_update("T1","CANCELED")])})
        row=self.point_wrapper(checker,a,0,self.bus)
        meta=copy.deepcopy(a["evidence"])
        for candidate,top,evidence in (
            ({**a,"evidence":{}},meta,row),
            (a,{},row),
            (a,meta,{**row,"evidence":{**row["evidence"],"static_sha256":"b"*64}})):
            result=assess_point({"journeys":[candidate],"evidence":top},[evidence],checked_at=NOW)
            self.assertFalse(result["candidate_assessments"][0]["disrupted"])
        conflicting=copy.deepcopy(row)
        conflicting["evidence"]["source_details"]["trip_updates"]["feed_version"]="different"
        # A flag claiming compatibility cannot contradict the reported version.
        result=assess_point({"journeys":[a],"evidence":meta},[conflicting],checked_at=NOW)
        self.assertFalse(result["candidate_assessments"][0]["disrupted"])
        self.assertEqual(result["candidate_assessments"][0]["leg_evidence"][0]["status"],"source_version_mismatch")

    def test_point_policy_never_uses_previous_summary_as_current_evidence(self):
        from transitsense.point_decisions import assess_point
        a=self.point_candidate("bus","T1","2026-12-25T12:25:00+05:30")
        b=self.point_candidate("bus","T2","2026-12-25T12:35:00+05:30")
        plan={"journeys":[a,b],"evidence":a["evidence"]}
        checker=self.checker({POSITIONS:_snapshot([_position("T1"),_position("T2")]),
                              UPDATES:_snapshot([_update("T1","CANCELED"),_update("T2")])})
        rows=[self.point_wrapper(checker,a,0,self.bus),self.point_wrapper(checker,b,1,self.bus)]
        previous=assess_point(plan,rows,checked_at=NOW)
        offline=assess_point(plan,rows,checked_at=NOW,live_requested=False,previous_summary=previous)
        self.assertEqual(offline["recommended_index"],0)
        self.assertEqual(offline["state"],"schedule_only")
        self.assertIn("historical only",offline["history_note"])

    def test_point_policy_known_late_candidate_is_not_recommended(self):
        from transitsense.point_decisions import assess_point
        a=self.point_candidate("bus","T1","2026-12-25T12:25:00+05:30")
        # Arrival at final destination includes mapped egress beyond the
        # timetable arrival. A deadline of 12:23 does not fit the candidate.
        result=assess_point({"journeys":[a],"evidence":a["evidence"]},[],
                            "2026-12-25T12:23:00+05:30",checked_at=NOW,live_requested=False)
        self.assertEqual(result["state"],"deadline_estimated_missed")
        self.assertIsNone(result["recommended_index"])
        self.assertEqual(result["schedule_best_index"],0)

if __name__=="__main__":unittest.main()
