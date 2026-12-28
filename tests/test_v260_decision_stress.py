"""Schedule counterfactual over actual trusted synthetic auto planner output."""
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

from scripts.evaluate_auto_decision import fixture,BASE,FIX_IDS
from transitsense import decision_stress
from transitsense.console import ConsoleService


class DecisionStressTests(unittest.TestCase):
    def setUp(self):
        tmp=self.enterContext(TemporaryDirectory())
        self.root=Path(tmp)/"fixture"
        fixture(self.root)
        self.denied=self.enterContext(patch("socket.socket.connect",side_effect=AssertionError("external prohibited")))
        self.svc=ConsoleService(self.root,self.root/"memory",walk_dir=self.root/"walk",clock=lambda:BASE,
            model_factory=lambda:None)

    def plan(self,minutes=180):
        req={"origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1],"depart_at":BASE.isoformat(),"live":False}
        if minutes is not None:req["arrive_by"]=(BASE+timedelta(minutes=minutes)).isoformat()
        r=self.svc.dispatch("auto-bus-decision",req)
        self.assertEqual(r["status"],"ok",r)
        return r

    def test_real_fixture_earlier_transfer_loses_to_direct_under_five_minute_scenario(self):
        planned=self.plan()
        original=deepcopy(planned)
        result=decision_stress.compare(planned)
        self.assertEqual(planned,original)
        self.assertEqual(result["status"],"ok")
        self.assertEqual([s["conditional_earliest_option"] for s in result["scenarios"]],[1,2,2,2])
        walk,direct=result["options"]
        self.assertEqual((walk["mode"],walk["connection_extra_seconds"],walk["mapped_transfer_walk_seconds"]),("walking_bus_change",217,363))
        self.assertEqual(direct["mode"],"direct_bus")
        self.assertIsNone(direct["connection_extra_seconds"])
        five=result["scenarios"][1]
        self.assertEqual(five["options"][0]["status"],"connection_requirement_not_met")
        self.assertIsNone(five["options"][0]["conditional_arrival"])
        self.assertEqual(five["options"][0]["remaining_connection_extra_seconds"],-83)
        self.assertEqual(five["options"][1]["conditional_arrival"],(BASE+timedelta(minutes=60)).isoformat())
        self.assertEqual(five["options"][1]["remaining_deadline_margin_seconds"],7200)
        self.assertNotIn("PRIVATE-",json.dumps(result))
        self.denied.assert_not_called()
        self.assertFalse(self.svc.memory_db.exists())

    def test_exact_deadline_counts_as_zero_margin_never_invents_connection(self):
        result=decision_stress.compare(self.plan(60))
        self.assertEqual(result["scenarios"][1]["options"][1]["remaining_deadline_margin_seconds"],0)
        self.assertEqual(result["scenarios"][1]["conditional_earliest_option"],2)
        self.assertIsNone(result["scenarios"][2]["conditional_earliest_option"])
        self.assertEqual(result["scenarios"][2]["options"][1]["status"],"estimated_late")

    def test_no_deadline_still_exposes_connection_requirement_not_met(self):
        result=decision_stress.compare(self.plan(None))
        self.assertEqual(result["scenarios"][0]["options"][0]["status"],"no_deadline_requested")
        self.assertIsNone(result["scenarios"][0]["options"][0]["remaining_deadline_margin_seconds"])
        self.assertEqual(result["scenarios"][1]["options"][0]["status"],"connection_requirement_not_met")
        self.assertEqual(result["scenarios"][1]["options"][1]["status"],"no_deadline_requested")

    def test_forged_transfer_time_and_noncanonical_fields_fail_closed(self):
        planned=self.plan()
        for field,value in (("actual_connection_seconds",9999),("min_total_seconds",1),
                            ("min_total_seconds",True),("mapped_walk_seconds",0)):
            with self.subTest(field=field):
                corrupt=deepcopy(planned);corrupt["journeys"][0]["transfer"][field]=value
                self.assertEqual(decision_stress.compare(corrupt)["status"],"invalid_static_scope")

    def test_never_uses_live_decision_as_hypothetical_input(self):
        planned=self.plan()
        baseline=decision_stress.compare(planned)
        planned["decision"]={"state":"confirmed_disruption_no_feasible_alternative","arbitrary_untrusted":"PRIVATE-extra"}
        planned["live_requested"]=True
        self.assertEqual(decision_stress.compare(planned),baseline)
        self.assertNotIn("PRIVATE-",json.dumps(baseline))

    def test_partial_negative_and_malformed_results_are_distinct(self):
        plan=self.plan()
        plan["coverage"]["search_truncated"]=True
        self.assertTrue(decision_stress.compare(plan)["search_partial"])
        plan["journeys"]=[];plan["status"]="partial_no_option"
        result=decision_stress.compare(plan)
        self.assertEqual(result["status"],"partial_no_option")
        self.assertFalse(result["scenarios"])
        plan["coverage"]["search_truncated"]=False;plan["status"]="no_route"
        self.assertEqual(decision_stress.compare(plan)["status"],"no_supported_option")
        self.assertEqual(decision_stress.compare(None)["status"],"invalid_static_scope")


if __name__=="__main__":unittest.main()
