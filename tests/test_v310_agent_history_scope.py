"""Exact dated history comparison under mixed remembered checks.

Fixtures only: actual local planner and isolated derived history, injected
provider/model callbacks. No external network and no private user data.
"""
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import sqlite3
import unittest

from scripts.evaluate_commute_agent import Harness, NAME, body_response
from scripts.evaluate_auto_decision import BASE
from transitsense import auto_commutes, commute_agent
from transitsense.gemini import GeminiModel, GeminiError

class HistoryScopeTests(unittest.TestCase):
    def setUp(self):
        work=self.enterContext(TemporaryDirectory())
        self.h=Harness(Path(work)/"fixture","v31-history")
        self.enterContext(patch("transitsense.console.get_json",side_effect=self.h.fetch))
        self.enterContext(patch("transitsense.console.time",SimpleNamespace(monotonic=lambda:self.h.elapsed)))
        self.enterContext(patch("socket.socket.connect",side_effect=self.h.denied))
        self.enterContext(patch("transitsense.gemini._post",side_effect=self.h.denied))

    def remember(self,depart,live=True):
        out=self.h.svc.dispatch("check-auto-commute",{"name":NAME,"revision":self.h.profile["revision"],
                    "depart_at":depart.isoformat(),"live":live,"remember":True})
        self.assertIn(out["status"],("ok","no_route","partial_no_option"))
        self.assertTrue(out["memory_change"]["recorded"])
        stamp=out["checked_at"]
        self.h.advance(61)
        return stamp

    def run_agent(self,expected_status="ok",**kwargs):
        h=self.h;before=h.digest();h.provider_requests.clear();h.decisions.clear();h.histories.clear()
        args={"name":NAME,"revision":h.profile["revision"],"depart_at":BASE.isoformat(),
              "get_profile":h.profile_read,"get_decision":h.decision_read,"get_history":h.history_read,
              "clock":lambda:h.now,"focus":"changes","live":True}
        result=commute_agent.run_commute_agent(**(args|kwargs))
        self.assertEqual(result["status"],expected_status,result)
        self.assertEqual(h.digest(),before)
        self.assertFalse(result["memory_written"])
        self.assertFalse(h.external)
        self.assertEqual(len(h.decisions),1)
        self.assertEqual(len(h.provider_requests),2 if (args|kwargs)["live"] else 0)
        self.assertNotIn(NAME,json.dumps(result))
        return result

    def projection(self,result,field):
        return next(r["data"] for r in result["evidence"] if r["id"]==field)

    def test_intervening_departure_preserves_same_sample_comparison(self):
        old=self.remember(BASE)
        self.h.provider_scenario="fresh"
        self.remember(BASE+timedelta(minutes=15),live=False)
        result=self.run_agent()
        d=self.projection(result,"D1");history=self.projection(result,"H1")
        self.assertEqual(d["recommended_option"],1)
        c=history["comparison"]
        self.assertEqual(history["valid_count"],2)
        self.assertTrue(c["comparable"] and c["changed"] and c["recommendation_changed"])
        self.assertIn("latest earlier valid remembered check for this exact dated sample",c["note"])
        self.assertIn("does not establish restored service",c["note"])
        self.assertIn(commute_agent.datetime.fromtimestamp(old,commute_agent.IST).isoformat(),c["note"])

    def test_no_same_sample_remains_incomparable(self):
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        c=self.projection(self.run_agent(),"H1")["comparison"]
        self.assertFalse(c["comparable"] or c["changed"])
        self.assertTrue(c["scope_changed"])

    def test_never_skip_newer_same_sample_different_live_scope(self):
        self.remember(BASE)
        self.remember(BASE,live=False)
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        c=self.projection(self.run_agent(),"H1")["comparison"]
        self.assertFalse(c["comparable"] or c["changed"])
        self.assertTrue(c["scope_changed"])
        self.assertIn("Schedule-only and live-check scopes differ",c["note"])

    def test_never_skip_newer_same_sample_source_mismatch(self):
        self.remember(BASE)
        newer=self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        rows=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        for row in rows:
            if row["checked_at"]==newer:row["summary"]["feed_version"]="fixture-replaced"
        c=self.projection(self.run_agent(get_history=lambda *_:deepcopy(rows)),"H1")["comparison"]
        self.assertFalse(c["comparable"] or c["changed"])
        self.assertTrue(c["scope_changed"])
        self.assertIn("Dated sample, source or bounded candidate scope changed",c["note"])

    def test_invalid_newest_same_sample_cannot_be_skipped(self):
        self.remember(BASE)
        newer=self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        rows=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        for row in rows:
            if row["checked_at"]==newer:row["summary"]["state"]="invalid"
        result=self.run_agent(get_history=lambda *_:deepcopy(rows))
        history=self.projection(result,"H1");c=history["comparison"]
        self.assertEqual((history["valid_count"],history["discarded_count"]),(2,1))
        self.assertFalse(c["comparable"] or c["changed"] or c["recommendation_changed"] or c["evidence_changed"])
        self.assertIn("1 remembered check(s) could not be validated",c["note"])
        self.assertNotIn("latest earlier valid remembered check",c["note"])
        self.assertNotIn("different departure",c["note"])
        self.assertEqual(self.projection(result,"D1")["recommended_option"],1)

    def test_production_storage_discarded_count_prevents_false_latest(self):
        self.remember(BASE)
        newer=self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        # Malformed content fixture: legacy history list continues to filter
        # it silently, while the agent-only read retains its aggregate count.
        with closing(sqlite3.connect(self.h.svc.memory_db)) as conn, conn:
            conn.execute("UPDATE auto_commute_history SET summary=? WHERE name=? AND revision=? AND checked_at=?",
                 ('{"PRIVATE-corrupt":"PRIVATE-raw"}',NAME,self.h.profile["revision"],newer))
        old=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        self.assertEqual(len(old),2)
        before=self.h.digest();self.h.provider_requests.clear()
        result=self.h.svc.dispatch("auto-commute-agent",{"name":NAME,"revision":self.h.profile["revision"],
             "depart_at":BASE.isoformat(),"focus":"changes","live":True,"use_model":False})
        self.assertEqual(result["status"],"ok",result)
        history=self.projection(result,"H1");c=history["comparison"]
        self.assertEqual((history["valid_count"],history["discarded_count"]),(2,1))
        self.assertFalse(c["comparable"] or c["changed"] or c["recommendation_changed"] or c["evidence_changed"])
        self.assertIn("could not be validated",c["note"])
        self.assertNotIn("different departure",c["note"])
        self.assertEqual(self.projection(result,"D1")["recommended_option"],1)
        self.assertEqual(self.h.digest(),before)
        self.assertEqual(len(self.h.provider_requests),2)
        self.assertFalse(self.h.external)
        self.assertNotIn("PRIVATE-corrupt",json.dumps(result))
        self.assertNotIn("PRIVATE-raw",json.dumps(result))

    def test_storage_invalid_timestamp_is_counted_not_filtered(self):
        self.remember(BASE)
        with closing(sqlite3.connect(self.h.svc.memory_db)) as conn, conn:
            conn.execute("INSERT INTO auto_commute_history VALUES (?,?,?,?,?)",
                (NAME,self.h.profile["revision"],"invalid-stamp","{}","invalid"))
        before=self.h.digest()
        legacy=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        counted=auto_commutes.history_with_discarded(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        self.assertEqual(len(legacy),1)
        self.assertEqual(counted,{"rows":legacy,"discarded_count":1})
        self.assertEqual(self.h.digest(),before)

    def test_unknown_discarded_metadata_unavailable_history_not_recommendation(self):
        self.remember(BASE)
        self.h.provider_scenario="fresh"
        rows=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        for envelope in ({"rows":rows}, {"rows":rows,"discarded_count":True},
                         {"rows":rows,"discarded_count":-1}, {"rows":rows,"discarded_count":20},
                         {"rows":rows,"discarded_count":0,"raw":"untrusted"}):
            with self.subTest(envelope=envelope):
                result=self.run_agent(expected_status="partial",live=False,get_history=lambda *_:envelope)
                self.assertEqual(self.projection(result,"H1"),{"status":"unavailable","records":[],"valid_count":0})
                self.assertEqual(self.projection(result,"D1")["recommended_option"],1)
                self.assertIn("Saved history unavailable",result["answer"])

    def test_storage_over_budget_is_unavailable(self):
        self.remember(BASE)
        with closing(sqlite3.connect(self.h.svc.memory_db)) as conn, conn:
            for n in range(auto_commutes.MAX_HISTORY):
                conn.execute("INSERT INTO auto_commute_history VALUES (?,?,?,?,?)",
                   (NAME,self.h.profile["revision"],1000+n,"{}","invalid"))
        before=self.h.digest()
        self.assertIsNone(auto_commutes.history_with_discarded(self.h.svc.memory_db,NAME,self.h.profile["revision"]))
        self.assertEqual(self.h.digest(),before)

    def test_never_skip_same_sample_source_timestamp_rollback(self):
        self.remember(BASE)
        self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        rows=auto_commutes.history(self.h.svc.memory_db,NAME,self.h.profile["revision"])
        # Independent projection control: compatible latest sample has later
        # provider timestamp than current. Older same-date record remains
        # available, but must not be chosen instead of the rollback record.
        valid,_=commute_agent._history_rows(rows,self.h.profile["revision"],self.h.now)
        same=[r for r in valid if r["depart_at"]==BASE.isoformat()]
        current=deepcopy(same[0]);current["checked_at"]=valid[0]["checked_at"]+1
        source=next(iter(current["source_timestamps"]))
        current["source_timestamps"][source]-=1
        comparison=commute_agent._history_projection(valid,0,current)["comparison"]
        self.assertFalse(comparison["comparable"] or comparison["changed"])
        self.assertIn("moved backwards",comparison["note"])

    def test_model_quota_fallback_retrieves_missing_current_and_same_sample(self):
        self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        self.h.provider_scenario="fresh"
        model_requests=[]
        class Quota:
            def next_action(_,question,declarations,history):
                model_requests.append(deepcopy((question,declarations,history)))
                if len(model_requests)==2:
                    raise GeminiError("Gemini rate limit or quota exceeded (HTTP 429).")
                return {"name":"get_history","args":{},"raw_content":{"role":"model","parts":[{"functionCall":{"name":"get_history","args":{}}}]}}
        result=self.run_agent(use_model=True,model_factory=Quota)
        self.assertEqual(result["model_status"],"quota_fallback")
        self.assertEqual(result["model_calls"],2)
        self.assertTrue(self.projection(result,"H1")["comparison"]["comparable"])
        self.assertEqual(self.h.histories,[True])
        self.assertEqual(self.projection(result,"D1")["recommended_option"],1)
        self.assertNotIn(NAME,json.dumps(model_requests))
        self.assertNotIn("2026-12-25",json.dumps(model_requests))

    def test_expired_live_fallback_uses_same_sample_without_live_claim(self):
        self.remember(BASE)
        self.remember(BASE+timedelta(minutes=15),live=False)
        actions=iter(("get_current","get_history","get_preferences","finish"))
        h=self.h
        class Delay:
            def next_action(_,question,declarations,history):
                tool=next(actions)
                if tool=="finish":h.advance(120)
                return {"name":tool,"args":{},"raw_content":{"role":"model","parts":[{"functionCall":{"name":tool,"args":{}}}]}}
        result=self.run_agent(use_model=True,model_factory=Delay)
        current=self.projection(result,"D1")
        self.assertTrue(current["live_expired_schedule_fallback"])
        self.assertFalse(current["live_checked"])
        self.assertEqual(current["recommended_option"],1)
        self.assertNotIn("alternative_recommended",json.dumps(current))
        c=self.projection(result,"H1")["comparison"]
        self.assertFalse(c["comparable"] or c["changed"])
        self.assertIn("latest earlier valid remembered check for this exact dated sample",c["note"])
        self.assertIn("Schedule-only and live-check scopes differ",c["note"])

if __name__=="__main__":unittest.main()
