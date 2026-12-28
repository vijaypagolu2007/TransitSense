"""Pure, conservative commute assessments and labelled synthetic replays.

Decisions operate on the static schedule itinerary and already-sanitized live
evidence.  They never call a provider, write memory, alter route calculations,
or claim that a timetable or heuristic prediction guarantees travel.
"""
from datetime import datetime, timedelta, timezone
import re


IST = timezone(timedelta(hours=5, minutes=30))
REPLAY_SCENARIOS = ("observed", "no_match", "stale", "cancellation",
                    "metro_advisory", "version_mismatch")
_OBSERVED = {"route_observed", "provider_matched_trip",
             "board_prediction_available", "leg_prediction_available"}
_PREDICTIONS = {"board_prediction_available", "leg_prediction_available"}
_STOPPED = {"provider_cancellation_reported", "provider_stop_skipped_reported"}
_MISMATCH = {"source_version_mismatch", "invalid_index_or_itinerary"}
_UNCHECKED = {"not_evaluated", "not_checked"}
_SOURCE_URLS = {
    "https://maps.reclaim.city/tgsrtc/rt/vehicle_positions.json",
    "https://maps.reclaim.city/tgsrtc/rt/trip_updates.json",
    "https://maps.reclaim.city/tgsrtc/rt/status.json",
    "https://metro.reclaim.city/rt/hyderabad/status.json",
    "https://metro.reclaim.city/rt/hyderabad/service_alerts.json",
    "https://raw.githubusercontent.com/reclaimchennai/India_GTFS/main/telangana/tgsrtc.zip",
    "https://raw.githubusercontent.com/reclaimchennai/India_GTFS/main/telangana/hyderabad/metro.zip",
}


def _moment(value):
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        if "T" not in value and " " not in value:
            return None  # Date-only or time-only input is ambiguous.
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    try:
        # The console's datetime-local inputs are explicitly Hyderabad time.
        if moment.utcoffset() is None:
            moment = moment.replace(tzinfo=IST)
        return moment.astimezone(IST)
    except (ValueError, OverflowError, OSError):
        return None


def _deadline(legs, arrive_by):
    """Use latest static arrival bounds only, never an estimate from live data."""
    deadline = _moment(arrive_by)
    latest, basis = None, "unknown"
    if legs:
        last = legs[-1]
        if "arrival_window" in last:
            window = last["arrival_window"]
            if isinstance(window, (list, tuple)) and len(window) == 2:
                early, late = map(_moment, window)
                if early is not None and late is not None and early <= late:
                    latest, basis = late, "static_arrival_window_latest"
        else:
            latest = _moment(last.get("arrival"))
            if latest is not None:
                basis = "static_schedule_only"
    if arrive_by is None:
        status = "not_requested"
    elif deadline is None or latest is None:
        status = "unknown"
    else:
        status = "within_schedule_only" if latest <= deadline else "after_schedule_only"
    return {
        "deadline_status": status, "deadline_basis": basis,
        "deadline_approximate": latest is not None,
        "scheduled_arrival_latest": latest.isoformat() if latest is not None else None,
        "arrive_by": deadline.isoformat() if deadline is not None else None,
    }


def _version(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) else None


def _digest(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value) else None


def _stamp(value):
    return value if type(value) is int and 0 < value < 2**63 else None


def _provenance(journey, live):
    static = journey.get("evidence") if isinstance(journey, dict) else None
    static = static if isinstance(static, dict) else {}
    live = live if isinstance(live, dict) else {}
    urls = []
    static_url = static.get("source")
    if isinstance(static_url, str) and static_url in _SOURCE_URLS:
        urls.append(static_url)
    if isinstance(live.get("sources"), list):
        for value in live["sources"]:
            if isinstance(value, str) and value in _SOURCE_URLS and value not in urls:
                urls.append(value)
    timestamps = {}
    details = live.get("source_details")
    if isinstance(details, dict):
        for source in ("vehicle_positions", "trip_updates", "service_alerts"):
            entry = details.get(source)
            if isinstance(entry, dict):
                instant = _stamp(entry.get("timestamp"))
                if instant is not None:
                    timestamps[source] = instant
        upstream = details.get("upstream")
        if isinstance(upstream, dict) and isinstance(upstream.get("timestamps"), list):
            stamps = [_stamp(value) for value in upstream["timestamps"]]
            stamps = [value for value in stamps if value is not None]
            if stamps:
                timestamps["oldest_upstream"] = min(stamps)
    return {
        "static_feed_version": _version(static.get("feed_version")),
        "static_sha256": _digest(static.get("sha256") or static.get("source_sha256")),
        "live_static_feed_version": _version(live.get("static_feed_version")),
        "live_checked_at": _stamp(live.get("checked_at")),
        "source_timestamps": timestamps,
        "source_urls": urls,
    }


def _state(state, severity, title, reason, next_step, live_confidence):
    return {"state": state, "severity": severity, "title": title, "reason": reason,
            "next_step": next_step, "live_confidence": live_confidence}


def _valid_legs(journey):
    if not isinstance(journey, dict):
        return []
    legs = journey.get("legs")
    return legs if isinstance(legs, list) and 1 <= len(legs) <= 2 and all(
        isinstance(leg, dict) and leg for leg in legs) else []


def _status(value):
    return value if isinstance(value, str) and len(value) <= 80 else "unknown"


def _positive_count(value):
    return type(value) is int and value > 0


def _annotations(legs, live):
    """Associate annotations by leg index, never by display route number."""
    result = {}
    ambiguous = set()
    invalid = False
    rows = live.get("legs")
    if not isinstance(rows, list):
        return [], True
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            invalid = True
            continue
        index = row.get("leg_index", i)
        if type(index) is not int or not 0 <= index < len(legs):
            invalid = True
            continue
        if index in result or index in ambiguous:
            invalid = True
            result.pop(index, None)
            ambiguous.add(index)
            continue
        expected, observed = legs[index].get("route_id"), row.get("route_id")
        if expected is not None and expected != observed:
            invalid = True
            continue
        result[index] = row
    return list(result.values()), invalid or len(result) != len(legs)


def _different_index(journey, live):
    static = journey.get("evidence")
    if not isinstance(static, dict):
        return False
    for static_key, live_key in (("feed_version", "static_feed_version"),
                                 ("sha256", "static_sha256"), ("mode", "mode")):
        left, right = static.get(static_key), live.get(live_key)
        if left and right and left != right:
            return True
    return False


def _contradictory_source(live, statuses):
    """Refuse positive annotations that contradict explicit source health."""
    details = live.get("source_details")
    if details is None:
        return False
    if not isinstance(details, dict):
        return True
    mode = live.get("mode")
    keys = (("service_alerts", "upstream") if mode == "metro" else
            ("vehicle_positions", "trip_updates") if set(statuses) & (_PREDICTIONS | _STOPPED | {"provider_matched_trip"})
            else ("vehicle_positions",))
    for key in keys:
        if key not in details:
            continue
        entry = details[key]
        if not isinstance(entry, dict):
            return True
        # Metro feeds may omit the static version; explicitly mismatched
        # versions are never sufficient. Bus versions must match if supplied.
        if entry.get("status") is not None and entry["status"] != "fresh":
            return True
        if ("version_matches" in entry and
                (entry["version_matches"] is False or
                 (mode == "bus" and entry["version_matches"] is not True))):
            return True
    return False


def assess(journey, live_evidence, arrive_by=None) -> dict:
    """Assess a schedule candidate plus an optional sanitized live annotation.

    The result describes whether there is enough evidence to rely on a
    candidate, NOT whether a vehicle will arrive, travel will succeed, or a
    person can safely make a transfer.  Input objects are never mutated.
    """
    legs = _valid_legs(journey)
    deadline = _deadline(legs, arrive_by)
    provenance = _provenance(journey, live_evidence)
    status = deadline["deadline_status"]
    if status == "within_schedule_only":
        deadline_reason = " The published schedule suggests arrival by the requested deadline, not a live guarantee."
    elif status == "after_schedule_only":
        deadline_reason = " The published schedule places arrival after the requested deadline."
    elif status == "unknown":
        deadline_reason = " The deadline fit could not be established from the schedule."
    else:
        deadline_reason = ""

    if not legs:
        decision = _state("no_schedule_candidate", "caution", "No schedule candidate",
                          "No schedule-supported itinerary was selected. This does not establish that service is unavailable.",
                          "Check the exact stops, travel time and published operator information; try a different departure.",
                          "not_checked")
    elif live_evidence is None or (
            isinstance(live_evidence, dict) and _status(live_evidence.get("status")) in _UNCHECKED):
        within = status == "within_schedule_only"
        decision = _state("within_schedule_only" if within else "schedule_only",
                          "info" if within else ("caution" if status == "after_schedule_only" else "neutral"),
                          "Within deadline on the published schedule" if within else "Schedule-based candidate only",
                          "This itinerary is based on published schedules or headways; current service has not been checked."
                          + deadline_reason,
                          "Check current service before relying on it; allow time for delays and transfers.",
                          "not_checked")
    elif not isinstance(live_evidence, dict):
        decision = _state("insufficient_live_evidence", "caution", "Live evidence insufficient",
                          "The live evidence response is invalid; service availability remains unknown." + deadline_reason,
                          "Refresh the evidence and check the operator's current information before travel.",
                          "insufficient")
    else:
        live = live_evidence
        top = _status(live.get("status"))
        annotations, incomplete = _annotations(legs, live)
        statuses = [_status(row.get("status")) for row in annotations]
        if _different_index(journey, live) or top in _MISMATCH or any(s in _MISMATCH for s in statuses):
            decision = _state("insufficient_live_evidence", "caution", "Live evidence does not match the schedule",
                              "Live evidence and the schedule index could not be associated reliably." + deadline_reason,
                              "Refresh or rebuild the matching schedule index, and recheck current service.",
                              "insufficient")
        elif _contradictory_source(live, statuses):
            decision = _state("insufficient_live_evidence", "caution", "Live evidence insufficient",
                              "The annotations do not agree with current source freshness or version information."
                              + deadline_reason,
                              "Recheck the live sources before relying on the itinerary.",
                              "insufficient")
        else:
            stopped = any(s in _STOPPED for s in statuses)
            advisories = [row for row in annotations
                          if _status(row.get("status")) == "relevant_advisory_observed"]
            no_service = any(isinstance(row.get("effect_counts"), dict)
                             and _positive_count(row["effect_counts"].get("NO_SERVICE"))
                             for row in advisories)
            if stopped or no_service:
                reason = ("A fresh provider cancellation or skipped-stop report concerns this scheduled trip."
                          if stopped else
                          "A relevant, time-overlapping published advisory reports no service on a journey leg.")
                decision = _state("do_not_rely", "danger", "Do not rely on this itinerary",
                                  reason + " The timetable alone does not resolve this disruption." + deadline_reason,
                                  "Recheck official service information and choose another verified travel option before departure.",
                                  "provider_disruption_reported")
            elif advisories:
                decision = _state("caution_advisory", "caution", "Relevant service advisory",
                                  "A published advisory overlaps the indexed journey; its effect on your actual travel time is not verified."
                                  + deadline_reason,
                                  "Review the current operator advisory and consider additional time or other available options.",
                                  "advisory_observed")
            elif (not incomplete and statuses and set(statuses).issubset(_OBSERVED)
                  and all(_positive_count(row.get("matched_buses")) for row in annotations)
                  and top in _OBSERVED | {"partial_live_evidence"}):
                predicted = bool(set(statuses) & _PREDICTIONS)
                reason = ("Fresh route-associated observations exist for the journey legs. "
                          "They do not confirm the selected scheduled trip, transfers or punctuality.")
                if predicted:
                    reason += " Provider predictions are estimates, not independently verified ETAs."
                decision = _state("route_observed", "caution" if status == "after_schedule_only" else "info",
                                  "Route observations available", reason + deadline_reason,
                                  "Recheck before departure and confirm actual departures and transfers with the operator.",
                                  "provider_estimate_only" if predicted else "route_level_only")
            else:
                if "no_matched_route_observed" in statuses or top == "no_matched_route_observed":
                    reason = "No qualifying matching bus observation was returned; that is not evidence that no buses are running."
                elif "no_relevant_advisory_observed" in statuses or top == "no_relevant_advisory_observed":
                    reason = "No matching service advisory was observed; this does not establish normal metro operation."
                elif any(s in _OBSERVED for s in statuses):
                    reason = "Only part of the journey has route observations; the other legs remain unverified."
                else:
                    reason = "Live evidence was stale, unavailable, incomplete or could not be matched reliably."
                decision = _state("insufficient_live_evidence", "caution", "Live evidence insufficient",
                                  reason + deadline_reason,
                                  "Check the operator's current service information and refresh live evidence before relying on the itinerary.",
                                  "insufficient")
    if legs and isinstance(journey, dict) and journey.get("route_validity") == "static_network_supported_with_assumed_transfer":
        decision["reason"] += " The itinerary also includes an assumed transfer buffer, not a verified connection."
    return {**decision, **deadline, "provenance": provenance}


def _synthetic_evidence(mode, state, *, count=None, effects=None):
    leg = {"leg_index": 0, "status": state}
    if count is not None:
        leg["matched_buses"] = count
    if effects is not None:
        leg["effect_counts"] = dict(effects)
        leg["matching_advisories"] = sum(effects.values())
    return {"synthetic": True, "mode": mode, "status": state,
            "legs": [leg], "sources": [], "source_details": {}}


def replay(scenario) -> dict:
    """Return a deterministic *synthetic* before/after decision example.

    No real feed timestamps, route IDs, provider URLs or source bodies are
    included. These are examples of decision rules and not live claims.
    """
    if scenario not in REPLAY_SCENARIOS:
        raise ValueError("Unknown synthetic replay scenario")
    mode = "metro" if scenario == "metro_advisory" else "bus"
    journey = {"legs": [{"departure": "2027-01-01T08:00:00+05:30",
                        "arrival": "2027-01-01T08:40:00+05:30",
                        "timing_basis": "schedule"}],
               "evidence": {"mode": mode, "feed_version": "synthetic-v1"}}
    arrive_by = "2027-01-01T09:00:00+05:30"
    observed = _synthetic_evidence("bus", "route_observed", count=2)
    absent = _synthetic_evidence("bus", "no_matched_route_observed", count=0)
    if scenario == "observed":
        previous, current = absent, observed
    elif scenario == "no_match":
        previous, current = observed, absent
    elif scenario == "stale":
        previous, current = observed, _synthetic_evidence("bus", "unknown_source")
    elif scenario == "cancellation":
        previous, current = observed, _synthetic_evidence("bus", "provider_cancellation_reported")
    elif scenario == "metro_advisory":
        previous = _synthetic_evidence("metro", "no_relevant_advisory_observed", effects={})
        current = _synthetic_evidence("metro", "relevant_advisory_observed",
                                      effects={"SIGNIFICANT_DELAYS": 1})
    else:
        previous, current = observed, _synthetic_evidence("bus", "source_version_mismatch")
    before, after = assess(journey, previous, arrive_by), assess(journey, current, arrive_by)
    return {"synthetic": True, "scenario": scenario,
            "label": "Synthetic replay — generated example, not actual live data",
            "journey": journey, "arrive_by": arrive_by,
            "previous": {"evidence": previous, "decision": before},
            "current": {"evidence": current, "decision": after},
            "decision": after, "changed": before["state"] != after["state"]}
