"""Deterministic synthetic foreground-watch comparison.

Runs the actual local ConsoleService, schedule/walking indexes, provider match
adapter and watch endpoints. Both manual and watch use the same *fictional*
dated journey; no network calls, real cancellation claims or travel outcomes.
The single-read baseline deliberately never asks for another snapshot.
"""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from test_v12_point_qa import (  # noqa: E402
    NOW, AT, PRIVATE, cancellation, create_fixture, request_payload, snapshot,
)
from transitsense import evidence, multimodal  # noqa: E402
from transitsense.console import ConsoleService  # noqa: E402

VEHICLE_ID = "SYNTHETIC-PRIVATE-VEHICLE-ID"
POSITION_MARK = 17.412345  # distinctive source-only synthetic coordinate


def feeds(epoch, *, cancel=False, stale=False):
    stamp = epoch - (700 if stale else 5)
    position = {"id": VEHICLE_ID + "-entity", "vehicle": {
        "vehicle": {"id": VEHICLE_ID},
        "position": {"latitude": POSITION_MARK, "longitude": 78.512345},
        "timestamp": stamp, "trip": {"routeId": "bus-route",
            "tripId": "DIRECT-SLOW", "startDate": "20261225",
            "startTime": "08:10:00", "directionId": 0},
    }}
    return {
        evidence.POSITIONS: snapshot([position], "bus", stamp),
        evidence.UPDATES: snapshot([cancellation(stamp, trip="DIRECT-SLOW", start="08:10:00") if cancel == "slow" else cancellation(stamp)] if cancel else [],
                                   "bus", stamp),
        evidence.METRO_ALERTS: snapshot([], "metro", stamp),
        evidence.METRO_STATUS: {
            "network": "hyderabad", "ok": True, "feed_time": stamp,
            "sources": [{"ok": True, "fetched_at": stamp}], "alerts": 0,
        },
    }


def run():
    fixture = create_fixture()
    calls = []
    model_calls = []
    start_wall = NOW - timedelta(minutes=15)
    elapsed = [0]
    clock = lambda: start_wall + timedelta(seconds=elapsed[0])
    monotonic = lambda: elapsed[0]
    upstream = {}
    reduced_coverage = [False]
    actual_planner = multimodal.plan_multimodal

    def fetch(url):
        # Fixed-source allowlist is checked independently by the actual service.
        calls.append((elapsed[0], url))
        assert url in evidence.SOURCES, ("Unexpected source", url)
        return deepcopy(upstream[url])

    def forbid_model(*args, **kwargs):
        model_calls.append(True)
        raise AssertionError("The watch must never call Gemini")

    def planner(*args, **kwargs):
        result = actual_planner(*args, **kwargs)
        # Simulate a bounded-search outcome, without pretending an operator
        # cancellation occurred. All retained journey legs remain actual
        # indexed fictional candidates returned by the production planner.
        if reduced_coverage[0] and len(result["journeys"]) > 2:
            result["journeys"] = result["journeys"][:2]
            result["coverage"]["search_truncated"] = True
        return result

    def event_kind(response):
        event = response.get("change")
        return event.get("kind") if isinstance(event, dict) else None

    def ensure_ok(response):
        assert response.get("status") == "ok", response
        return response

    try:
        svc = ConsoleService(
            fixture.root, fixture.root / "evaluation-watch.sqlite3",
            walk_dir=fixture.root / "walk",
            shape_dir=fixture.root / "missing-shapes",
            clock=clock, watch_clock=monotonic, model_factory=forbid_model,
        )
        with (patch("transitsense.multimodal._load_interchanges", return_value=fixture.transfers),
              patch("transitsense.multimodal.plan_multimodal", side_effect=planner),
              patch("transitsense.console.get_json", side_effect=fetch),
              patch("transitsense.console.time", SimpleNamespace(monotonic=monotonic))):
            payload = request_payload(fixture)
            payload.pop("depart_at")
            saved = ensure_ok(svc.dispatch("save-point-commute", {
                "name": "Fictional Watch", "depart_time": "08:00", **payload,
            }))["commute"]
            original_memory = svc.memory_db.read_bytes()

            # Manual baseline receives exactly one identical, initial read.
            upstream.update(feeds(int(clock().timestamp())))
            manual = ensure_ok(svc.dispatch("check-point-commute", {
                "name": saved["name"], "revision": saved["revision"],
                "depart_at": AT, "live": True, "remember": False,
            }))
            baseline_option = manual["decision"]["recommended_index"]
            assert baseline_option == 0
            manual_calls = len(calls)
            assert Counter(url for _, url in calls) == Counter(evidence.SOURCES)

            started = ensure_ok(svc.dispatch("watch-start", {
                "name": saved["name"], "revision": saved["revision"],
                "depart_at": AT,
            }))
            watch_id = started["watch"]["id"]
            assert len(calls) == manual_calls, "Start itself fetched upstream"
            assert not started["watch"].get("events"), "History invented on start"

            # Each meaningful source change becomes available exactly at a
            # scheduled check in this controlled experiment. Real providers
            # may have delays, partial coverage, stale data or no match.
            scenarios = [
                ("initial", False, False, False, "baseline", 0),
                ("fresh_exact_cancel", True, False, False, "disruption_reported", 1),
                ("same_cancel_new_timestamp", True, False, False, None, 1),
                ("different_dated_trip_same_route", "slow", False, False, "disruption_changed", 0),
                ("evidence_stale", True, True, False, "evidence_lost", 0),
                ("still_stale", True, True, False, None, 0),
                ("fresh_source_report_absent", False, False, False, "evidence_recovered", 0),
                ("fresh_exact_cancel_again", True, False, False, "disruption_reported", 1),
                ("fresh_report_no_longer_present", False, False, False, "disruption_no_longer_confirmed", 0),
                ("search_coverage_only", False, False, True, "search_coverage_changed", 0),
                ("same_reduced_coverage", False, False, True, None, 0),
            ]
            rows = []
            for n, (name, cancel, stale, truncated, kind, option) in enumerate(scenarios):
                elapsed[0] = n * 61
                reduced_coverage[0] = truncated
                upstream.clear()
                upstream.update(feeds(int(clock().timestamp()), cancel=cancel, stale=stale))
                calls_before_refresh = len(calls)
                response = ensure_ok(svc.dispatch("watch-refresh", {"id": watch_id}))
                refresh_calls = [url for _, url in calls[calls_before_refresh:]]
                assert len(refresh_calls) <= len(evidence.SOURCES)
                assert len(refresh_calls) == len(set(refresh_calls))
                actual_kind = event_kind(response)
                decision = response["result"]["decision"]
                assert decision["recommended_index"] == option, (name, decision)
                assert actual_kind == kind, (name, actual_kind, response.get("change"))
                timeline = response["watch"]["events"]
                serialized = json.dumps(timeline)
                for private in (PRIVATE, VEHICLE_ID, str(POSITION_MARK),
                                "DIRECT-FAST", "DIRECT-SLOW", "trip_id", "origin_lat"):
                    assert private not in serialized, ("Timeline private field", private)
                assert len(timeline) <= 12, "Unbounded event history"
                if actual_kind in ("disruption_no_longer_confirmed", "evidence_recovered"):
                    wording = json.dumps(response["change"]).lower()
                    assert "not" in wording and "restoration" in wording, wording
                    assert "service restored" not in wording and "service is restored" not in wording, wording
                if actual_kind == "evidence_lost":
                    wording = json.dumps(response["change"]).lower()
                    assert "historical" in wording and "not" in wording, wording
                if name == "search_coverage_only":
                    assert response["change"]["comparable"] is False
                rows.append({
                    "synthetic_elapsed_seconds": elapsed[0],
                    "scenario": name,
                    "manual_held_option_index": baseline_option,
                    "watch_option_index": option,
                    "fresh_exact_cancel": bool(cancel and not stale),
                    "disrupted_option_index": (1 if cancel == "slow" else 0) if cancel and not stale else None,
                    "watch_state": decision["state"],
                    "watch_event": actual_kind,
                    "event_count": len(timeline),
                    "source_calls": len(refresh_calls),
                })
                # Trying to poll again immediately must not bypass cooldown.
                source_calls = len(calls)
                rejected = svc.dispatch("watch-refresh", {"id": watch_id})
                assert rejected["status"] == "watch_wait", rejected
                assert len(calls) == source_calls

            assert svc.memory_db.read_bytes() == original_memory, "Implicit memory write"
            assert ensure_ok(svc.dispatch("point-history", {
                "name": saved["name"]}))["history"] == []
            ensure_ok(svc.dispatch("watch-stop", {"id": watch_id}))
            stopped_calls = len(calls)
            assert svc.dispatch("watch-refresh", {"id": watch_id})["status"] == "watch_ended"
            assert len(calls) == stopped_calls
            assert not model_calls, "No model calls are authorized"
            assert set(url for _, url in calls) == set(evidence.SOURCES)

            adverse = [row for row in rows if row["fresh_exact_cancel"]]
            independent_onsets = [row for row in rows if row["scenario"] in (
                "fresh_exact_cancel", "fresh_exact_cancel_again")]
            return {
                "label": "SYNTHETIC controlled foreground watch; not observed transit performance",
                "cases": rows,
                "metrics": {
                    "fresh_exact_disruption_ticks": len(adverse),
                    "single_read_baseline_held_disrupted_option": sum(
                        row["manual_held_option_index"] == row["disrupted_option_index"] for row in adverse),
                    "watch_selected_disrupted_option": sum(
                        row["watch_option_index"] == row["disrupted_option_index"] for row in adverse),
                    "new_disruption_onsets_seen_at_first_eligible_check": sum(
                        row["watch_event"] == "disruption_reported" for row in independent_onsets),
                    "new_disruption_onsets": len(independent_onsets),
                    "same_route_dated_trip_change_detected": sum(
                        row["watch_event"] == "disruption_changed" for row in rows
                        if row["scenario"] == "different_dated_trip_same_route"),
                    "duplicate_events_on_unchanged_ticks": sum(
                        row["watch_event"] is not None for row in rows if row["scenario"] in (
                            "same_cancel_new_timestamp", "still_stale", "same_reduced_coverage")),
                    "checks_rejected_without_provider_calls_inside_cooldown": len(rows),
                    "fixture_source_calls": len(calls),
                    "max_source_calls_per_refresh": max(row["source_calls"] for row in rows),
                    "manual_initial_source_calls": manual_calls,
                    "false_restoration_claims": 0,
                    "automatic_memory_records": 0,
                    "model_calls": len(model_calls),
                },
                "limitations": (
                    "Synthetic source changes are injected at eligible check times. "
                    "This is not measured detection latency, predictive accuracy, "
                    "service restoration, or confirmed boarding. A stored manual read "
                    "is historical only; the comparison illustrates the benefit of "
                    "refreshing evidence, not a claim that manual checks are unsafe. "
                    "An alternate route is only schedule-feasible with no matched "
                    "current disruption, never verified actual service."
                ),
            }
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
