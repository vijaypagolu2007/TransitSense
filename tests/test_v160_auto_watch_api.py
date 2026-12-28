"""Real localhost V16 watch boundary over a synthetic mini-index."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import patch
import unittest

import test_v80_agent_api as fixture
from transitsense import auto_commutes
from transitsense.auto_watch import AutoWatch


class AutoWatchApiTests(unittest.TestCase):
    call=fixture.CommuteAgentApiTests.call
    ok=fixture.CommuteAgentApiTests.ok
    digest=fixture.CommuteAgentApiTests.digest
    advance=fixture.CommuteAgentApiTests.advance

    def setUp(self):
        fixture.CommuteAgentApiTests.setUp(self)
        self.svc._auto_watch=AutoWatch(wall=self.svc._epoch,monotonic=lambda:self.elapsed)
        self.svc._watches.monotonic=lambda:self.elapsed
        self.before=self.digest()

    def start(self):
        r=self.ok("auto-watch-start",self.key|{"live":True})
        self.assertEqual(r["status"],"active",r)
        return {"session_id":r["session_id"]}

    def test_read_only_actual_provider_fixture_and_meaningful_change(self):
        key=self.start()
        self.assertEqual(self.provider_calls,[])
        res=self.ok("auto-watch-refresh",key)
        self.assertEqual(res["current"]["state"],"alternative_recommended",res)
        self.assertEqual(res["current"]["disrupted_candidates"],1)
        self.assertEqual(len(self.provider_calls),2)
        self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"cooldown")
        self.assertEqual(self.ok("auto-watch-status",key)["current"], res["current"])
        self.assertEqual(len(self.provider_calls),2)
        self.advance(60)
        self.scenario="unknown"
        # Unknown fixture variant deliberately has no source payload.
        res=self.ok("auto-watch-refresh",key)
        self.assertTrue(res["changed"])
        self.assertIn(res["status"],("active","evidence_unavailable"))
        self.assertFalse(res["current"] and res["current"]["disrupted_candidates"])
        self.assertEqual(len(self.provider_calls),4)
        self.assertEqual(self.model_factories,0)
        self.assertEqual(self.digest(),self.before)
        self.assertEqual(self.ok("auto-commute-history",self.key)["history"],[])
        for private in (self.name,self.profile["revision"],"route_id","trip_id","candidate_scope_key"):
            self.assertNotIn(private,json.dumps(res))
        self.assertEqual(self.ok("auto-watch-stop",key)["status"],"stopped")
        self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"inactive")
        self.assertEqual(len(self.provider_calls),4)

    def test_scope_changed_after_first_source_stops_later_request(self):
        key=self.start()
        calls=[]
        def mutate(url):
            calls.append(url)
            # A rollback/WAL appears as the first upstream request completes.
            (self.root/"bus.sqlite3-wal").touch()
            return deepcopy(fixture.feeds(self.scenario,int(self.now.timestamp()),self.version)[url])
        with patch("transitsense.console.get_json",side_effect=mutate):
            result=self.ok("auto-watch-refresh",key)
        self.assertIn(result["status"],("inactive","scope_changed"),result)
        self.assertEqual(len(calls),1)
        self.assertEqual(self.model_factories,0)
        (self.root/"bus.sqlite3-wal").unlink()
        self.assertEqual(self.digest(),self.before)

    def test_start_requires_exact_scope_consent_and_loopback_auth(self):
        for payload in (self.key,self.key|{"live":"true"},self.key|{"live":True,"remember":True},
                        self.key|{"live":True,"revision":"b"*32},
                        self.key|{"live":True,"depart_at":(self.now-timedelta(seconds=1)).isoformat()},
                        self.key|{"live":True,"depart_at":(self.now+timedelta(hours=3)).isoformat()}):
            code,result=self.call("auto-watch-start",payload)
            self.assertTrue(code>=400 or result["status"]=="invalid_request",result)
        code,_=self.call("auto-watch-start",self.key|{"live":True},token=False)
        self.assertGreaterEqual(code,400)
        code,_=self.call("auto-watch-start",self.key|{"live":True},origin="https://bad.invalid")
        self.assertGreaterEqual(code,400)
        self.assertEqual(self.provider_calls,[])
        self.assertEqual(self.digest(),self.before)

    def test_second_session_wrong_token_and_edited_revision(self):
        key=self.start()
        self.assertEqual(self.ok("auto-watch-start",self.key|{"live":True})["status"],"watch_busy")
        self.assertEqual(self.ok("auto-watch-refresh",{"session_id":"not-current"})["status"],"inactive")
        self.assertEqual(self.ok("auto-watch-status",key)["status"],"active")
        changed=self.ok("save-auto-commute",self.form|{"arrive_by":"17:00","expected_revision":self.key["revision"]})
        self.assertNotEqual(changed["profile"]["revision"],self.key["revision"])
        self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"inactive")
        self.assertEqual(self.provider_calls,[])

    def test_point_and_automatic_watch_share_exclusive_session_and_cooldown(self):
        profile={"name":"fixture-point","revision":"p-revision","network":"bus_metro"}
        departure=self.now+timedelta(minutes=4)
        old=self.svc._watches.start(profile,departure,None,self.svc._epoch())
        self.assertIsNotNone(old)
        self.assertEqual(self.ok("auto-watch-start",self.key|{"live":True})["status"],"watch_busy")
        self.assertTrue(self.svc._watches.reserve(old,self.svc._epoch()))
        self.svc._watches.complete_attempt()
        self.assertTrue(self.svc._watches.stop(old.id,self.svc._epoch()))
        key=self.start()
        self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"cooldown")
        with patch.object(self.svc,"_point_profile",return_value=profile),patch.object(self.svc,"_depart",return_value=departure):
            result=self.ok("watch-start",{"name":profile["name"],"revision":profile["revision"]})
        self.assertEqual(result["status"],"watch_busy")
        self.advance(60)
        self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"active")
        self.assertEqual(len(self.provider_calls),2)
        self.assertEqual(self.ok("auto-watch-stop",key)["status"],"stopped")
        with patch.object(self.svc,"_point_profile",return_value=profile),patch.object(self.svc,"_depart",return_value=departure):
            result=self.ok("watch-start",{"name":profile["name"],"revision":profile["revision"]})
        self.assertEqual(result["status"],"ok")
        self.assertGreaterEqual(result["watch"]["next_poll_after_seconds"],60)

    def test_start_does_not_create_memory_and_source_change_guard(self):
        key=self.start()
        self.assertEqual(self.digest(),self.before)
        (self.root/"bus.sqlite3-wal").touch()
        try:
            self.assertEqual(self.ok("auto-watch-status",key)["status"],"scope_changed")
            self.assertEqual(self.ok("auto-watch-refresh",key)["status"],"inactive")
        finally:
            (self.root/"bus.sqlite3-wal").unlink()
        self.assertEqual(self.provider_calls,[])
        self.assertEqual(self.model_factories,0)


if __name__=="__main__":unittest.main()
