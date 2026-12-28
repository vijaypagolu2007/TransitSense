"""Controlled local auto watch tests: no network, model, database or scheduler."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from threading import Thread, Event
import unittest

from transitsense import auto_commutes
from transitsense.auto_watch import AutoWatch


REV="a"*32
A="1"*64
B="2"*64
NOW=1798200000


class AutoWatchTests(unittest.TestCase):
    def setUp(self):
        self.wall=NOW;self.mono=10.0;self.guard=True;self.calls=0
        self.watch=AutoWatch(wall=lambda:self.wall,monotonic=lambda:self.mono)
        self.depart=datetime.fromtimestamp(NOW+1800,timezone.utc)
        self.deadline=datetime.fromtimestamp(NOW+5400,timezone.utc)

    def advance(self,n):
        self.wall+=n;self.mono+=n

    def start(self):
        ans=self.watch.start(REV,self.depart,self.deadline,guard=lambda:self.guard)
        self.assertEqual(ans["status"],"active",ans)
        return ans["session_id"]

    def result(self, state="live_evidence_unknown", floor=None, *, scope="3"*64):
        self.calls+=1
        disrupted=state=="alternative_recommended"
        positive=disrupted or state=="route_observed"
        stamp=self.wall-5
        summary={"checked_at":self.wall,"depart_at":self.depart.isoformat(),"arrive_by":self.deadline.isoformat(),
                 "feed_sha256":"4"*64,"feed_version":"v1","graph_sha256":"5"*64,
                 "candidate_scope_key":scope,"search_truncated":False,"state":state,
                 "deadline_status":"within_schedule_only","recommendation_key":B if disrupted else A,
                 "schedule_best_key":A,"disrupted_candidate_keys":[A] if disrupted else [],
                 "source_timestamps":({"vehicle_positions":stamp,"trip_updates":stamp} if disrupted else
                                      {"vehicle_positions":stamp} if positive else {}),
                 "candidate_count":2,"disrupted_candidates":int(disrupted),"deadline_fitting_candidates":2,
                 "checked_legs":2,"unknown_legs":0 if positive else 2,
                 "scope_key":auto_commutes.scope_key(REV,self.depart,self.deadline)}
        return {"summary":summary,"minimum_evidence_timestamp":(stamp if floor is None and positive else floor)}

    def tick(self, token, result=None):
        return self.watch.tick(token,guard=lambda:self.guard,recompute=result or self.result)

    def test_change_unknown_and_duplicate_with_no_private_projection(self):
        token=self.start()
        r=self.tick(token,lambda:self.result("route_observed"))
        self.assertEqual(r["current"]["state"],"route_observed")
        self.assertTrue(r["changed"]);self.assertEqual(r["next_poll_after_seconds"],60)
        self.assertEqual(self.tick(token)["status"],"cooldown")
        self.assertEqual(self.calls,1)
        self.advance(60)
        r=self.tick(token,lambda:self.result("alternative_recommended"))
        self.assertTrue(r["changed"]);self.assertEqual(r["current"]["disrupted_candidates"],1)
        self.assertEqual(r["events"][-1]["kind"],"recommendation_changed")
        self.advance(60)
        r=self.tick(token)
        self.assertEqual(r["current"]["state"],"live_evidence_unknown")
        self.assertEqual(r["events"][-1]["kind"],"disruption_no_longer_confirmed")
        self.advance(60)
        r=self.tick(token)
        self.assertFalse(r["changed"]);self.assertEqual(len(r["events"]),3)
        for private in (REV,A,B,"candidate_scope_key","feed_version"):
            self.assertNotIn(private,json.dumps(r))

    def test_missing_stale_and_expired_evidence_is_not_current(self):
        token=self.start()
        r=self.tick(token,lambda:self.result("alternative_recommended",self.wall-91))
        self.assertEqual(r["status"],"evidence_unavailable");self.assertIsNone(r["current"])
        self.advance(60)
        r=self.tick(token,lambda:self.result("alternative_recommended",self.wall-89))
        self.assertIsNotNone(r["current"])
        self.advance(2)
        r=self.watch.status(token,guard=lambda:True)
        self.assertIsNone(r["current"])

    def test_scope_candidate_change_and_profile_guard_stop(self):
        token=self.start();self.tick(token);self.advance(60)
        self.assertEqual(self.tick(token,lambda:self.result(scope="6"*64)),{"status":"scope_changed"})
        self.advance(60);token=self.start();self.guard=False
        self.assertEqual(self.tick(token),{"status":"scope_changed"})
        self.assertEqual(self.calls,2)

    def test_rollback_and_idle_expiry(self):
        token=self.start();self.tick(token)
        self.wall-=1
        self.assertEqual(self.watch.status(token,guard=lambda:True),{"status":"inactive"})
        self.wall=NOW;self.advance(60);token=self.start();self.advance(150)
        self.assertEqual(self.tick(token),{"status":"inactive"})
        self.assertEqual(self.calls,1)

    def test_stop_in_flight_and_restart_global_cooldown(self):
        token=self.start();entered=Event();release=Event();responses=[]
        def slow():
            entered.set();release.wait(2);return self.result()
        thread=Thread(target=lambda:responses.append(self.tick(token,slow)));thread.start()
        self.assertTrue(entered.wait(2))
        self.assertEqual(self.tick(token)["status"],"checking")
        self.assertEqual(self.watch.stop(token),{"status":"stopped"})
        self.assertEqual(self.watch.start(REV,self.depart,self.deadline,guard=lambda:True)["status"],"watch_busy")
        self.advance(10);release.set();thread.join(2)
        self.assertEqual(responses,[{"status":"inactive"}])
        replacement=self.start()
        self.assertEqual(self.tick(replacement)["status"],"cooldown")
        self.advance(59);self.assertEqual(self.tick(replacement)["status"],"cooldown")
        self.advance(1);self.assertIsNotNone(self.tick(replacement)["current"])

    def test_slow_completion_cooldown_and_guard_after_callback(self):
        token=self.start()
        def slow():
            self.advance(10);return self.result()
        r=self.tick(token,slow)
        self.assertEqual(r["next_poll_after_seconds"],60)
        self.advance(59);self.assertEqual(self.tick(token)["status"],"cooldown")
        self.advance(1)
        def changed():
            self.guard=False;return self.result()
        self.assertEqual(self.tick(token,changed),{"status":"scope_changed"})

    def test_malformed_result_and_source_rollback_clear_evidence(self):
        token=self.start();first=self.result("route_observed")
        self.tick(token,lambda:first)
        self.advance(60)
        later=self.result("alternative_recommended")
        later["summary"]["source_timestamps"]["vehicle_positions"]=NOW-6
        r=self.tick(token,lambda:later)
        self.assertEqual(r["status"],"evidence_unavailable")
        self.assertIsNone(r["current"])
        self.advance(60)
        raw=self.result();raw["raw_provider"]="private"
        self.assertIsNone(self.tick(token,lambda:raw)["current"])

    def test_session_hard_limit_and_departure_cap(self):
        self.depart=datetime.fromtimestamp(NOW+121,timezone.utc)
        token=self.start();self.tick(token)
        self.advance(60);self.tick(token);self.advance(60);self.tick(token)
        self.advance(1)
        self.assertEqual(self.tick(token),{"status":"inactive"})
        self.depart=datetime.fromtimestamp(self.wall+7201,timezone.utc)
        self.assertEqual(self.watch.start(REV,self.depart,self.deadline,guard=lambda:True)["status"],"invalid_scope")


if __name__=="__main__":unittest.main()
