"""Optional actual local V46 fault matrix; all fixtures synthetic.

Runs the nine named regression cases through real SQLite, launcher subprocesses,
and localhost HTTP as applicable. No source download, live provider or model.
JSON report includes fixed case names and statuses, never paths or wall-time.
"""
from __future__ import annotations
from contextlib import redirect_stdout,redirect_stderr
import io
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tests"))
from test_v460_fault_recovery import V46FaultRecoveryTests

CASES=(
    ("wal_committed_wrong_mode","test_committed_wal_cannot_hide_wrong_mode"),
    ("rollback_shape_walk","test_active_rollback_journals_are_busy_and_close_recovers"),
    ("empty_sidecars","test_sidecar_presence_even_empty_is_conservative_and_read_only"),
    ("mid_read_mutation","test_changed_stat_or_new_sidecar_during_inspection_fails_closed"),
    ("whole_report_bus_race","test_whole_report_rejects_bus_changed_after_successful_read"),
    ("whole_report_optional_race","test_whole_report_rejects_optional_source_changed_after_read"),
    ("three_digit_sibling","test_direct_three_digit_sibling_and_legacy_name_recognized"),
    ("missing_corrupt_http_recovery","test_missing_corrupt_and_restored_http_indexes"),
    ("port_conflict_restart","test_launcher_port_conflict_then_restart_and_actual_http"),
)

def main():
    out=[]
    for case,method in CASES:
        result=unittest.TestResult()
        # Test diagnostics may contain synthetic temporary paths. Keep only
        # the fixed result state; use unittest directly for full diagnostics.
        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
            V46FaultRecoveryTests(method).run(result)
        status=("failed" if not result.wasSuccessful() else
                "skipped" if result.skipped else "passed")
        out.append({"case":case,"status":status})
    metrics={"cases":len(out),"passed":sum(x["status"]=="passed" for x in out),
             "skipped":sum(x["status"]=="skipped" for x in out),
             "failed":sum(x["status"]=="failed" for x in out)}
    print(json.dumps({"scope":"synthetic_local_fault_recovery",
          "metrics":metrics,"cases":out,
          "limits":"No actual transit feed, production data, browser, external model or physical Windows validation."},
          ensure_ascii=True,sort_keys=True,indent=2))
    return 1 if metrics["failed"] or metrics["skipped"] else 0

if __name__=="__main__":
    raise SystemExit(main())
