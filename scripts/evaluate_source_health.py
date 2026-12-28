"""Controlled source-health evaluation, entirely synthetic and offline.

Run ``python -B -m scripts.evaluate_source_health``. The report contains only
fixed scenario names, diagnostic states and aggregate counts. No requests,
model calls, private data, timestamps of real vehicles, or user memory.
"""
from collections import Counter
from copy import deepcopy
import json
from transitsense.source_health import diagnose, MAX_ENTITIES

NOW = 1_798_200_000
VERSION = "fictional-health-v1"
# Each scenario's expected overall, provider, and positions/updates states
# is declared independently before running the production implementation.
SCENARIOS = (
    ("full_fresh", "healthy", "accepted", "accepted", "accepted"),
    ("positions_only", "healthy", "accepted", "accepted", "not_requested"),
    ("status_only", "degraded", "accepted", "not_requested", "not_requested"),
    ("missing_status", "unavailable", "unavailable", "provider_rejected", "provider_rejected"),
    ("offline_last_good", "unavailable", "unhealthy", "provider_rejected", "provider_rejected"),
    ("status_stale", "unavailable", "stale", "provider_rejected", "provider_rejected"),
    ("status_future", "unavailable", "future_dated", "provider_rejected", "provider_rejected"),
    ("status_bad_boolean", "unavailable", "malformed", "provider_rejected", "provider_rejected"),
    ("status_generated_stale", "unavailable", "stale", "provider_rejected", "provider_rejected"),
    ("header_stale", "degraded", "accepted", "stale", "accepted"),
    ("header_future", "degraded", "accepted", "future_dated", "accepted"),
    ("header_skew", "degraded", "accepted", "out_of_sync", "accepted"),
    ("header_wrong_version", "degraded", "accepted", "version_mismatch", "accepted"),
    ("status_wrong_version", "unavailable", "accepted", "version_mismatch", "version_mismatch"),
    ("expected_version_unknown", "unavailable", "accepted", "version_unknown", "version_unknown"),
    ("incremental", "degraded", "accepted", "malformed", "accepted"),
    ("missing_positions", "degraded", "accepted", "unavailable", "accepted"),
    ("malformed_entity_list", "degraded", "accepted", "malformed", "accepted"),
    ("oversized_entity_list", "degraded", "accepted", "malformed", "accepted"),
    ("all_entities_old", "degraded", "accepted", "accepted", "accepted"),
    ("zero_entities", "degraded", "accepted", "accepted", "accepted"),
    ("opaque_optional_metadata", "degraded", "accepted", "accepted", "accepted"),
    ("mixed_entity_ages", "healthy", "accepted", "accepted", "accepted"),
    ("freshness_boundary", "healthy", "accepted", "accepted", "accepted"),
)


def entity(stamp=NOW-5, key="vehicle"):
    return {"id": "PRIVATE-fixture-entity", key: {
        "timestamp": stamp, "vehicle": {"id": "PRIVATE-fixture-vehicle"},
        "trip": {"tripId": "PRIVATE-fixture-trip", "routeId": "PRIVATE-fixture-route"},
        "position": {"latitude": 17.41999999, "longitude": 78.51999999},
    }}


def feed(rows, stamp=NOW-5):
    return {"header": {"timestamp": stamp, "feedVersion": VERSION,
                       "incrementality": "FULL_DATASET"}, "entity": rows}


def inputs(name):
    status = {"ok": True, "feed_time": NOW-5, "generated": NOW-3,
              "last_ok": NOW-5, "static_feed_version": VERSION,
              "vehicles": 10, "on_trip": 1, "input_age_s": 8, "feed_written": True}
    positions = feed([entity()])
    updates = feed([entity(key="tripUpdate")])
    args = {"status": status, "positions": positions, "updates": updates,
            "now": NOW, "expected_version": VERSION}
    if name == "full_fresh": pass
    elif name == "positions_only": del args["updates"]
    elif name == "status_only": del args["positions"]; del args["updates"]
    elif name == "missing_status": args["status"] = None
    elif name == "offline_last_good": status["ok"] = False
    elif name == "status_stale": status["feed_time"] = NOW-91
    elif name == "status_future": status["feed_time"] = NOW+31
    elif name == "status_bad_boolean": status["ok"] = "true"
    elif name == "status_generated_stale": status["generated"] = NOW-91
    elif name == "header_stale": positions["header"]["timestamp"] = NOW-91
    elif name == "header_future": positions["header"]["timestamp"] = NOW+31
    elif name == "header_skew": positions["header"]["timestamp"] = NOW-36
    elif name == "header_wrong_version": positions["header"]["feedVersion"] = "fictional-other"
    elif name == "status_wrong_version": status["static_feed_version"] = "fictional-other"
    elif name == "expected_version_unknown": args["expected_version"] = None
    elif name == "incremental": positions["header"]["incrementality"] = "DIFFERENTIAL"
    elif name == "missing_positions": args["positions"] = None
    elif name == "malformed_entity_list": positions["entity"] = {"oops": "PRIVATE-fixture-opaque"}
    elif name == "oversized_entity_list": positions["entity"] = [None]*(MAX_ENTITIES+1)
    elif name == "all_entities_old": positions["entity"] = [entity(NOW-91)]
    elif name == "zero_entities": positions["entity"] = []
    elif name == "opaque_optional_metadata":
        status.update(error="PRIVATE-fixture-opaque", vehicles="PRIVATE-fixture-opaque", on_route=True)
    elif name == "mixed_entity_ages":
        positions["entity"] = [entity(NOW-91), entity(NOW+31), entity(NOW-3), entity(None),
                                {"isDeleted": True}, {"isDeleted": "true", "vehicle": {"timestamp": NOW}}, None]
    elif name == "freshness_boundary":
        positions["entity"] = [entity(str(NOW-90)), entity(NOW+30), entity(NOW-91), entity(NOW+31)]
    else: raise AssertionError("Unknown fixture")
    return args


def run():
    reports = []
    feed_states = Counter()
    total_counts = Counter()
    for name, h, ps, vp, tu in SCENARIOS:
        args = inputs(name)
        before = deepcopy(args)
        r = diagnose(**args)
        if args != before:
            raise AssertionError(f"Input mutated: {name}")
        actual = (r["status"], r["provider"]["state"], r["positions"]["state"], r["trip_updates"]["state"])
        if actual != (h, ps, vp, tu):
            raise AssertionError(f"Unexpected gate: {name} {actual}")
        if "PRIVATE-" in json.dumps(r) or "17.41999999" in json.dumps(r) or "78.51999999" in json.dumps(r):
            raise AssertionError("Raw fixture payload leaked")
        for endpoint in ("positions", "trip_updates"):
            block = r[endpoint]
            feed_states[block["state"]] += 1
            counts = block["entity_counts"]
            if block["state"] == "accepted":
                if counts["total"] != sum(v for k, v in counts.items() if k != "total"):
                    raise AssertionError("Entity count accounting mismatch")
                total_counts.update(counts)
            elif counts is not None:
                raise AssertionError("Rejected feed published counts")
        reports.append({"scenario": name, "health": actual[0], "provider": actual[1],
                        "positions": actual[2], "trip_updates": actual[3],
                        "positions_counts": r["positions"]["entity_counts"],
                        "trip_updates_counts": r["trip_updates"]["entity_counts"]})
    return {"scope": "Fictional source-health fixtures; not service or a fleet estimate.",
            "metrics": {"scenarios": len(SCENARIOS), "controlled_cases": len(SCENARIOS), "mismatches": 0,
                        "expected_states_matched": len(reports),
                        "feed_state_counts": dict(sorted(feed_states.items())), "entity_row_counts": dict(sorted(total_counts.items())),
                        "external_provider_requests": 0, "model_calls": 0, "memory_writes": 0},
            "results": reports}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
