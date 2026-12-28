"""Controlled schedule stress evaluation using the actual local auto planner.

No live/model calls; no memory; no predicted delay or guarantee. The fixed
synthetic case deliberately has an earlier walking change and later direct
bus. Expected conditional choices are declared independently before running.
"""
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.evaluate_auto_decision import fixture, BASE, FIX_IDS
from transitsense import decision_stress
from transitsense.console import ConsoleService

CASES=(
    ("ample_deadline",180,(1,2,2,2)),
    ("exact_deadline_at_five_minutes",60,(1,2,None,None)),
    ("deadline_missed_in_all_stressed_samples",45,(1,None,None,None)),
    ("no_deadline",None,(1,2,2,2)),
)


def run():
    rows=[];model=[];sockets=[];providers=[]
    def forbid(calls):
        def no(*a,**k):
            calls.append(True)
            raise AssertionError("No upstream request allowed")
        return no
    with TemporaryDirectory() as temp:
        root=Path(temp)/"fixture";fixture(root)
        svc=ConsoleService(root,root/"no-memory.sqlite3",walk_dir=root/"walk",
                           clock=lambda:BASE,model_factory=forbid(model))
        with patch("socket.socket.connect",side_effect=forbid(sockets)),patch(
                "transitsense.console.get_json",side_effect=forbid(providers)):
            for name,minutes,expected in CASES:
                form={"origin_id":FIX_IDS[0],"destination_id":FIX_IDS[-1],
                      "depart_at":BASE.isoformat(),"live":False}
                if minutes is not None:form["arrive_by"]=(BASE+timedelta(minutes=minutes)).isoformat()
                plan=svc.dispatch("auto-bus-decision",form)
                assert plan["status"]=="ok"
                original=deepcopy(plan)
                report=decision_stress.compare(plan)
                assert report["status"]=="ok" and plan==original
                choices=[s["conditional_earliest_option"] for s in report["scenarios"]]
                assert choices==list(expected),name
                assert report["options"][0]["connection_extra_seconds"]==217
                assert report["scenarios"][1]["options"][0]["status"]=="connection_requirement_not_met"
                assert report["scenarios"][1]["options"][0]["conditional_arrival"] is None
                assert "PRIVATE-" not in json.dumps(report)
                rows.append({"scenario":name,"conditional_choices":choices,
                             "walking_connection_extra_seconds":217,
                             "five_minute_transfer_status":"connection_requirement_not_met",
                             "search_partial":report["search_partial"]})
            # Fail closed if the prior exact planner proof is changed,
            # without accepting a client-supplied interval or missing field.
            for name,field,value in (("forged_connection_interval","actual_connection_seconds",9999),
                                     ("missing_required_interval","min_total_seconds",None),
                                     ("boolean_interval","min_total_seconds",True)):
                bad=deepcopy(plan)
                bad["journeys"][0]["transfer"][field]=value
                result=decision_stress.compare(bad)
                assert result["status"]=="invalid_static_scope" and not result["scenarios"]
                rows.append({"scenario":name,"status":"invalid_static_scope"})
            partial=deepcopy(plan);partial["coverage"]["search_truncated"]=True
            result=decision_stress.compare(partial)
            assert result["search_partial"] is True
            rows.append({"scenario":"partial_scope","search_partial":True})
            assert not svc.memory_db.exists() and not model and not sockets and not providers
    return {"scope":"Controlled hypothetical equal per-bus arrival delays; no live or predicted service.",
            "metrics":{"controlled_cases":len(rows),"mismatches":0,"external_provider_requests":len(providers),
                       "model_calls":len(model),"memory_writes":0,"external_socket_attempts":len(sockets)},
            "results":rows}


if __name__=="__main__":
    print(json.dumps(run(),sort_keys=True,indent=2,ensure_ascii=True,allow_nan=False))
