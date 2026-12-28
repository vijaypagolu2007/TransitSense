"""Opt-in stress projection, actual local planner, no extra planner or I/O."""
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import patch
import unittest

import test_v80_agent_api as fixtures
import test_v70_point_api as point
from transitsense import auto_walking_transfer, point_bus_auto, decision_stress


class SavedStressAPI(unittest.TestCase):
    call=fixtures.CommuteAgentApiTests.call
    ok=fixtures.CommuteAgentApiTests.ok
    digest=fixtures.CommuteAgentApiTests.digest

    def setUp(self):
        fixtures.CommuteAgentApiTests.setUp(self)
        self.before=self.digest()

    def test_saved_schedule_optin_uses_exactly_one_planner_and_no_new_effects(self):
        base=self.ok("check-auto-commute",self.key)
        with patch.object(auto_walking_transfer,"plan",wraps=auto_walking_transfer.plan) as plan:
            stressed=self.ok("check-auto-commute",self.key|{"stress":True})
        self.assertEqual(plan.call_count,1)
        report=stressed.pop("schedule_stress")
        self.assertEqual(base,stressed)
        self.assertEqual(report["status"],"ok")
        self.assertEqual([s["conditional_earliest_option"] for s in report["scenarios"]],[1,2,2,2])
        for private in (self.name,self.profile["revision"],"PRIVATE-","trip_id","route_id"):
            self.assertNotIn(private,json.dumps(report))
        self.assertEqual(self.provider_calls,[])
        self.assertEqual(self.model_factories,0)
        self.assertEqual(self.digest(),self.before)

    def test_invalid_stress_with_live_or_remember_is_rejected_before_planner(self):
        with patch.object(auto_walking_transfer,"plan",wraps=auto_walking_transfer.plan) as plan:
            for extra in ({"stress":True,"live":True},{"stress":True,"remember":True},
                          {"stress":"true"},{"stress":True,"candidate_objects":[]},
                          {"stress":True,"delay_minutes":30}):
                code,data=self.call("check-auto-commute",self.key|extra)
                self.assertTrue(code>=400 or data["status"]=="invalid_request",data)
            self.assertEqual(plan.call_count,0)
        self.assertEqual(self.provider_calls,[])
        self.assertEqual(self.digest(),self.before)

    def test_exact_stop_action_and_false_default(self):
        payload={"origin_id":self.form["origin_id"],"destination_id":self.form["destination_id"],
                 "depart_at":(self.now+timedelta(minutes=5)).isoformat(),"live":False}
        base=self.ok("auto-bus-decision",payload)
        self.assertEqual(self.ok("auto-bus-decision",payload|{"stress":False}),base)
        report=self.ok("auto-bus-decision",payload|{"stress":True})
        self.assertEqual(report.pop("schedule_stress")["status"],"ok")
        self.assertEqual(report,base)
        self.assertFalse(self.provider_calls)

    def test_source_changed_during_stress_projection_discards_entire_result(self):
        compare=decision_stress.compare
        def mutate(result):
            report=compare(result)
            (self.root/"bus.sqlite3-wal").touch()
            return report
        with patch.object(decision_stress,"compare",side_effect=mutate):
            code,result=self.call("check-auto-commute",self.key|{"stress":True})
        try:
            self.assertTrue(code>=400 or result["status"]=="unavailable",result)
            self.assertNotIn("schedule_stress",result)
            self.assertNotIn("journeys",result)
        finally:
            (self.root/"bus.sqlite3-wal").unlink(missing_ok=True)
        self.assertFalse(self.provider_calls)
        self.assertEqual(self.digest(),self.before)


class PointStressAPI(unittest.TestCase):
    def test_verified_point_final_arrival_includes_egress_and_no_extra_planner(self):
        with point.fixture() as (svc,calls):
            base=svc.dispatch("auto-point-bus",point.request())
            self.assertEqual(base["status"],"ok")
            with patch.object(point_bus_auto,"plan",wraps=point_bus_auto.plan) as plan:
                stressed=svc.dispatch("auto-point-bus",point.request(stress=True))
            self.assertEqual(plan.call_count,1)
            report=stressed.pop("schedule_stress")
            # Existing runtime telemetry naturally varies between independent calls.
            stressed["coverage"].pop("elapsed_seconds");base["coverage"].pop("elapsed_seconds")
            self.assertEqual(stressed,base)
            self.assertEqual(report["options"][0]["scheduled_arrival"],base["journeys"][0]["arrival"])
            self.assertEqual(report["options"][0]["deadline_margin_seconds"],210)
            self.assertIsNone(report["scenarios"][1]["conditional_earliest_option"])
            self.assertEqual(report["scenarios"][1]["options"][0]["remaining_deadline_margin_seconds"],-90)
            self.assertEqual(report["scenarios"][1]["options"][0]["conditional_arrival"],"2026-12-25T08:31:30+05:30")
            self.assertFalse(calls)
            self.assertNotIn('"lat"',json.dumps(report))
            self.assertFalse(svc.memory_db.exists())

    def test_mapped_point_transfer_counterfactual_no_later_bus_is_inferred(self):
        from scripts.evaluate_point_bus_auto import fixture,DEPART
        from transitsense.console import ConsoleService
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as work:
            root=Path(work)/"fixture"
            graph,origin,dest=fixture(root,"direct_plus_transfer",True)
            svc=ConsoleService(root,root/"memory",walk_dir=root/"walk",clock=lambda:DEPART)
            with patch("socket.socket.connect",side_effect=AssertionError("no external")) as deny:
                r=svc.dispatch("auto-point-bus",{"origin":origin,"destination":dest,
                    "depart_at":DEPART.isoformat(),"arrive_by":(DEPART+timedelta(hours=4)).isoformat(),
                    "allow_transfer":True,"stress":True})
            self.assertEqual(r["status"],"ok")
            report=r["schedule_stress"]
            self.assertEqual([s["conditional_earliest_option"] for s in report["scenarios"]],[1,2,2,2])
            first=report["options"][0]
            self.assertEqual(first["connection_extra_seconds"],25)
            self.assertEqual(first["scheduled_arrival"],r["journeys"][0]["arrival"])
            self.assertEqual(report["scenarios"][1]["options"][0]["status"],"connection_requirement_not_met")
            self.assertIsNone(report["scenarios"][1]["options"][0]["conditional_arrival"])
            self.assertEqual(report["scenarios"][1]["options"][1]["conditional_arrival"],"2026-12-25T14:51:30+05:30")
            deny.assert_not_called()
            self.assertFalse(svc.memory_db.exists())

    def test_forged_final_arrival_rejected_before_stress_projection(self):
        with point.fixture() as (svc,calls):
            plan=point_bus_auto.plan
            def forged(*a,**k):
                result=plan(*a,**k);result["journeys"][0]["arrival"]="2026-12-25T08:00:00+05:30"
                return result
            with patch.object(point_bus_auto,"plan",side_effect=forged):
                result=svc.dispatch("auto-point-bus",point.request(stress=True))
            self.assertNotEqual(result["status"],"ok")
            self.assertNotIn("schedule_stress",result)
            self.assertFalse(calls)


if __name__=="__main__":unittest.main()
