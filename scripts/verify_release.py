"""Run every public synthetic evaluator twice and check the actual results.

Run the separate unittest suite with python -B -m unittest discover -s tests.
This command checks deterministic fixture behavior, never transit accuracy.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# Each evaluator checks individual outcomes. Independently enforce the expected
# workload and key acceptance criteria, so empty or reduced reports cannot pass.
OFFLINE = dict(mismatches=0, external_provider_requests=0, model_calls=0, memory_writes=0)
WALK = dict(external_provider_or_model_calls=0, automatic_memory_records=0)
EVALUATORS = {
    "access_screening": dict(OFFLINE, controlled_cases=2, legacy_verified_candidates=0,
                             screened_verified_candidates=4),
    "agent_history_scope": dict(OFFLINE, controlled_cases=9, exact_dated_baselines=6,
                                incomparable_controls=7),
    "agent_protocol": dict(OFFLINE, controlled_cases=10, privacy_allowlist_verified_cases=10,
                           fixture_model_calls=10),
    "auto_commute_watch": dict(OFFLINE, controlled_cases=10, setup_profile_writes=10),
    "auto_decision": dict(decision_cases=23, memory_cases=14, all_fresh_adverse_cases=7,
                          decision_recommended_disrupted_any=0, decision_retained_disrupted_with_alternative=0,
                          false_disruptions_in_negative_controls=0, external_provider_requests=0,
                          model_calls=0, automatic_history_records=0),
    "auto_departure_advisor": dict(OFFLINE, controlled_cases=12, scope_changes_discarded=2),
    "auto_walking_transfer": dict(WALK, cases=17, false_walking_options_in_negative_controls=0,
                                  auto_verified_direct_options=4, auto_verified_walking_options=4),
    "bus_watch": dict(watch_ticks=13, watch_selected_disrupted_transfer=0, automatic_history_records=0,
                      false_restoration_claims=0),
    "commute_agent": dict(controlled_cases=22, external_provider_requests=0, model_real_calls=0,
                          mismatches=0, memory_writes=0, paired_lane_matches=4),
    "decision_stress": dict(OFFLINE, controlled_cases=8, external_socket_attempts=0),
    "departure_advisor": dict(WALK, scenarios=6, fixed_deadline_mismatches=0, invalid_margin_count=0),
    "live_board": dict(scenarios=20, false_promotions_in_negative_controls=0, external_provider_requests=0,
                       model_calls=0, automatic_memory_records=0),
    "map_identity_diagnostics": dict(OFFLINE, controlled_cases=19, known_route_controls=6,
                                     unknown_route_controls=13),
    "point_bus_auto": dict(OFFLINE, controlled_cases=15, exact_stop_zero_walk_endpoints=3),
    "point_decisions": dict(decision_case_assertions_passed=18, raw_identity_cases_passed=5,
                            memory_cases_passed=6, false_disruption_controls_passed=5),
    "point_discovery": dict(OFFLINE, controlled_cases=8, verified_suggestions=3),
    "routing_recovery": dict(OFFLINE, controlled_cases=18, successful_retries=18),
    "snap_screening": dict(OFFLINE, controlled_cases=4, screened_verified_options=2),
    "source_health": dict(OFFLINE, controlled_cases=24, expected_states_matched=24),
    "source_observability": dict(OFFLINE, controlled_cases=15, rejected_malformed_or_nonmonotonic_series=6),
    "walk_to_stops": dict(WALK, scenarios=8, false_paths_in_negative_controls=0),
    "walking_transfer": dict(WALK, scenarios=12, false_options_in_negative_controls=0),
    "watch": dict(checks_rejected_without_provider_calls_inside_cooldown=11,
                  watch_selected_disrupted_option=0, false_restoration_claims=0,
                  automatic_memory_records=0, model_calls=0),
}


def check_inventory(root=ROOT):
    found = {p.stem.removeprefix("evaluate_") for p in (root / "scripts").glob("evaluate_*.py")}
    changed = found.symmetric_difference(EVALUATORS)
    if changed:
        raise ValueError(f"Evaluator inventory differs: {sorted(changed)}")


def worker(name):
    """Run one evaluator in a fresh interpreter. Only local HTTP is needed."""
    if not __debug__ or name not in EVALUATORS:
        raise ValueError("Unknown evaluator or disabled assertions")
    blocked = []

    def guard(event, args):
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            host = args[0]
        elif event in ("socket.connect", "socket.sendto", "socket.bind"):
            host = args[1][0]
        else:
            return
        if host != "127.0.0.1":
            blocked.append(event)
            raise PermissionError("External networking disabled for synthetic evaluations")

    sys.addaudithook(guard)
    runpy.run_module(f"scripts.evaluate_{name}", run_name="__main__")
    if blocked:
        raise RuntimeError("External network attempt during evaluation")


def run_step(args, label):
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("GOOGLE", "GEMINI", "TRANSITSENSE", "PYTHONOPTIMIZE"))}
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8:strict", PYTHONDONTWRITEBYTECODE="1", NO_PROXY="*")
    result = subprocess.run([sys.executable, "-B", *args], cwd=ROOT, env=env, capture_output=True, timeout=180)
    if result.returncode:
        details = result.stderr.decode("utf-8", errors="replace")[-4000:]
        raise ValueError(f"{label} failed (exit {result.returncode})\n{details}")
    return result


def validate(name, report):
    if not isinstance(report, dict) or not isinstance(report.get("metrics"), dict):
        raise ValueError(f"{name}: missing metrics")
    metrics = report["metrics"]
    for key, expected in EVALUATORS[name].items():
        if type(metrics.get(key)) is not int or metrics[key] != expected:
            raise ValueError(f"{name}: expected {key}={expected}")
    if name == "bus_watch":
        for key in ("external_provider_calls", "model_calls"):
            if type(report.get(key)) is not int or report[key] != 0:
                raise ValueError(f"{name}: expected {key}=0")

    if name == "point_decisions":
        counts = {"decision_cases": 18, "raw_matcher_cases": 5, "memory_cases": 6}
    elif name == "auto_decision":
        counts = {"decision_cases": 23, "memory_cases": 14}
    else:
        count_key = {
            "bus_watch": "watch_ticks", "watch": "checks_rejected_without_provider_calls_inside_cooldown",
            "auto_walking_transfer": "cases",
        }.get(name, "controlled_cases" if "controlled_cases" in EVALUATORS[name] else "scenarios")
        rows_key = "results" if name in ("source_health", "auto_commute_watch", "decision_stress") else "cases"
        counts = {rows_key: metrics[count_key]}
    for key, count in counts.items():
        rows = report.get(key)
        if not isinstance(rows, list) or len(rows) != count or not all(isinstance(row, dict) and row for row in rows):
            raise ValueError(f"{name}: expected {count} rows in {key}")
    return sum(counts.values())


def evaluator(name):
    args = ["-c", "import sys; from scripts.verify_release import worker; worker(sys.argv.pop())", name]
    first = run_step(args, name + " first run")
    second = run_step(args, name + " repeat")
    if first.stdout != second.stdout:
        raise ValueError(f"{name}: stdout differs across identical local runs")
    report = json.loads(first.stdout.decode("utf-8"))
    count = validate(name, report)
    return {"name": name, "fixture_rows": count, "runs": 2, "byte_identical": True,
            "captured_stdout_sha256": hashlib.sha256(first.stdout).hexdigest()}


def main():
    try:
        if not __debug__:
            raise ValueError("Synthetic evaluation requires Python assertions")
        check_inventory()
        proofs = [evaluator(name) for name in EVALUATORS]
        print(json.dumps({
            "scope": "Synthetic fixtures only. Rows include watch ticks and memory checks. No travel outcomes.",
            "status": "ok", "controlled_evaluators_passed": len(proofs), "controlled_runs": 2 * len(proofs),
            "fixture_rows_per_pass": sum(p["fixture_rows"] for p in proofs), "evaluators": proofs,
        }, indent=2, ensure_ascii=True))
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(ascii(str(exc)), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
