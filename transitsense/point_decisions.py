"""Pure, deterministic recommendation for saved point-to-point pilot checks.

Schedule and mapped-walk timing is independent from provider evidence. Live
observations, predictions, and advisory absence never guarantee service, and
historical records never act as current evidence or carry ETA predictions.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from .map_geometry import inside_bbox
import hashlib
import json
import re

from .live import BUS_MAX_AGE, METRO_MAX_AGE

MODES = ("bus", "metro")
DEADLINES = {"not_requested", "unknown", "within_schedule_only", "after_schedule_only"}
STATES = {
    "no_supported_journey", "partial_search_no_option", "schedule_only",
    "deadline_estimated_missed", "live_evidence_unknown", "route_observed",
    "provider_trip_evidence", "metro_advisory_observed", "alternative_recommended",
    "confirmed_disruption_no_feasible_alternative", "alternative_due_to_advisory",
    "metro_no_service_advisory_no_feasible_alternative",
}
DISRUPTIONS = {"provider_cancellation_reported", "provider_stop_skipped_reported"}
TRIP_STATES = {"provider_matched_trip", "board_prediction_available",
               "leg_prediction_available"}
BUS_POSITIVE = {"route_observed", "no_matched_route_observed"} | TRIP_STATES | DISRUPTIONS
METRO_POSITIVE = {"relevant_advisory_observed", "no_relevant_advisory_observed"}
EVIDENCE_STATES = BUS_POSITIVE | METRO_POSITIVE | {
    "not_checked", "invalid_or_mismatched", "stale_or_future", "unknown",
    "unknown_source", "malformed_source", "source_version_mismatch",
    "invalid_index_or_itinerary", "unknown_upstream_freshness",
    "unknown_advisory_scope", "metro_no_service_advisory",
}
SOURCE_KEYS = ("vehicle_positions", "trip_updates", "service_alerts", "oldest_upstream")
COUNT_KEYS = (
    "matched_buses", "matching_advisories", "confirmed_disruption_legs",
    "checked_legs", "unknown_legs", "candidate_count", "disrupted_candidates",
    "deadline_fitting_candidates", "advisory_no_service_candidates",
)
_DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")
_VERSION = re.compile(r"[A-Za-z0-9_.:-]{1,128}\Z")
_PUBLIC_ROUTE_ID = re.compile(r"[A-Za-z0-9_.:/-]{1,128}\Z")


def _digest(value):
    return value.lower() if isinstance(value, str) and _DIGEST.fullmatch(value) else None


def _version(value):
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


def _route_id(value):
    return value if isinstance(value, str) and _PUBLIC_ROUTE_ID.fullmatch(value) else None


def _moment(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value


def _stamp(value):
    if isinstance(value, datetime):
        dt = _moment(value)
        if dt is None:
            return None
        try:
            value = int(dt.timestamp())
        except (ValueError, OverflowError, OSError):
            return None
    return value if type(value) is int and 0 < value < 2**63 else None


def _fresh(stamp, now, age):
    stamp = _stamp(stamp)
    return stamp is not None and now is not None and -30 <= now - stamp <= age


def _positive_int(value):
    return type(value) is int and 0 < value <= 1_000_000


def _count(value):
    return value if type(value) is int and 0 <= value <= 1_000_000 else None


def static_leg_key(leg):
    """Bind a *locally associated* singleton check to the exact dated leg.

    This private transient hash contains no user coordinates or positions. It
    is used for association only and is never included in commute memory.
    """
    if not isinstance(leg, dict):
        return None
    fields = ("mode", "trip_id", "route_id", "service_date", "from_stop_id", "to_stop_id",
              "from_sequence", "to_sequence", "direction_id", "timing_basis", "departure", "arrival",
              "departure_window", "arrival_window")
    if (leg.get("mode") not in MODES
            or any(not isinstance(leg.get(k), str) or not leg[k] for k in
                   ("trip_id", "route_id", "service_date", "from_stop_id", "to_stop_id",
                    "timing_basis"))
            or type(leg.get("from_sequence")) is not int
            or type(leg.get("to_sequence")) is not int
            or leg["from_sequence"] >= leg["to_sequence"]):
        return None
    try:
        raw = json.dumps({k: leg.get(k) for k in fields}, sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


_IST=timezone(timedelta(hours=5,minutes=30))

def _timed_bounds(value,side):
    if not isinstance(value,dict):return None
    raw=value.get(side+'_window');exact=value.get(side);instant=_moment(exact)
    if raw is None:return (instant,instant) if instant is not None else None
    if not isinstance(raw,(list,tuple)) or len(raw)!=2:return None
    low,high=map(_moment,raw)
    if low is None or high is None or low>high:return None
    if exact is not None and (instant is None or low!=high or low!=instant):return None
    return low,high

def _dated_bus_bounds(leg):
    try:
        day=date.fromisoformat(leg['service_date'])
        if day.isoformat()!=leg['service_date'] or leg['from_sequence']<0 or leg['to_sequence']<0:return None
    except (ValueError,TypeError,KeyError):return None
    dep,arr=_timed_bounds(leg,'departure'),_timed_bounds(leg,'arrival')
    if dep is None or arr is None or not all(x.astimezone(_IST).date()>=day for x in (*dep,*arr)):return None
    if any(a<d for d,a in zip(dep,arr)) or arr[0]-dep[0]!=arr[1]-dep[1]:return None
    basis=leg.get('timing_basis')
    if basis=='frequency_estimated':
        if dep[0]>=dep[1] or arr[0]>=arr[1] or leg.get('departure') is not None or leg.get('arrival') is not None:return None
    elif basis in {'schedule','schedule_approximate','frequency_exact'}:
        if dep[0]!=dep[1] or arr[0]!=arr[1] or _moment(leg.get('departure')) is None or _moment(leg.get('arrival')) is None:return None
    else:return None
    return dep,arr

def _bus_only_scope(planned):
    cov=planned.get('coverage') if isinstance(planned,dict) else None
    return isinstance(cov,dict) and cov.get('network_scope')=='bus_only'

def _explicit_bus_transfer_scope(planned):
    if not _bus_only_scope(planned):return False
    cov=planned['coverage']
    return (planned.get('network')=='bus_only' and type(planned.get('bus_transfers')) is int and planned['bus_transfers']==1
            and type(cov.get('max_bus_transfers')) is int and cov['max_bus_transfers']==1)

def _valid_same_stop_bus_transfer(planned,journey,legs):
    if not _explicit_bus_transfer_scope(planned) or journey.get('mode')!='bus' or type(journey.get('transfers')) is not int or journey['transfers']!=1 or journey.get('route_validity')!='static_network_with_same_stop_bus_transfer':return False
    first,second=legs
    if first['trip_id']==second['trip_id'] or first['to_stop_id']!=second['from_stop_id'] or _meta(planned,journey,'bus') is None:return False
    a,b=_dated_bus_bounds(first),_dated_bus_bounds(second)
    if a is None or b is None:return False
    t=journey.get('transfer')
    if not isinstance(t,dict) or t.get('kind')!='same_stop_wait' or t.get('from_mode')!='bus' or t.get('to_mode')!='bus' or t.get('from_stop_id')!=first['to_stop_id'] or t.get('to_stop_id')!=second['from_stop_id']:return False
    if any(k in t for k in ('path','walking_path','geometry','walk','walk_path_m','distance_m')):return False
    buffer=t.get('buffer_seconds');wait=t.get('actual_minimum_wait_seconds');minimum=t.get('min_transfer_seconds');allowance=t.get('station_access_allowance_seconds')
    if type(buffer) is not int or buffer<300 or type(minimum) is not int or minimum!=buffer or type(wait) is not int or wait<buffer or type(allowance) is not int or allowance!=0:return False
    if t.get('basis') not in ('same_stop_assumed_buffer','gtfs_transfer','gtfs_transfer_assumed_buffer'):return False
    first_latest=a[1][1];second_earliest=b[0][0]
    if (second_earliest-first_latest).total_seconds()!=wait or _moment(t.get('departure'))!=first_latest or _moment(t.get('arrival'))!=second_earliest:return False
    walks=journey.get('walks')
    if not isinstance(walks,list) or len(walks)!=2 or any(not isinstance(w,dict) for w in walks) or [w.get('kind') for w in walks]!=['access','egress']:return False
    expected_stop_items=(walks[0].get('to'),walks[1].get('from'))
    if any(not isinstance(x,dict) for x in expected_stop_items) or expected_stop_items[0].get('stop_id')!=first['from_stop_id'] or expected_stop_items[1].get('stop_id')!=second['to_stop_id']:return False
    graph_hashes=[];times=[]
    for w in walks:
        if w.get('type')!='osm_pedestrian_path' or not isinstance(w.get('path'),list) or not 2<=len(w['path'])<=30000:return False
        if any(not isinstance(p,dict) or not inside_bbox(p.get('lat'),p.get('lon')) for p in w['path']):return False
        vals=[w.get(k) for k in ('distance_m','estimated_seconds','origin_snap_m','destination_snap_m','elapsed_seconds','station_access_allowance_seconds')]
        if any(type(v) is not int or v<0 for v in vals):return False
        distance,seconds,g1,g2,elapsed,station=vals
        if max(g1,g2)>30 or distance+g1+g2>1800 or not 0<seconds<=1502 or elapsed!=seconds or station!=0:return False
        start,end=_moment(w.get('departure')),_moment(w.get('arrival'))
        if start is None or end is None or (end-start).total_seconds()!=elapsed:return False
        proof=w.get('evidence');digest=_digest(proof.get('sha256')) if isinstance(proof,dict) else None
        if digest is None:return False
        graph_hashes.append(digest);times.append((start,end,elapsed))
    graph=_digest(planned.get('walk_graph_sha256'))
    if planned.get('walk_graph_sha256') is not None and graph is None:return False
    if graph_hashes[0]!=graph_hashes[1] or (graph is not None and graph_hashes[0]!=graph):return False
    start=_moment(planned.get('depart_at'));jstart=_moment(journey.get('depart_at'))
    if start is None or jstart!=start or times[0][0]!=start or times[0][1]>a[0][0] or times[1][0]!=b[1][1]:return False
    end=_timed_bounds(journey,'arrival');egress=timedelta(seconds=times[1][2])
    if end is None or end!=(b[1][0]+egress,b[1][1]+egress) or times[1][1]!=end[1]:return False
    return True

def _legs(journey,planned=None):
    legs=journey.get('legs') if isinstance(journey,dict) else None
    if not isinstance(legs,list) or not 1<=len(legs)<=2:return []
    if any(static_leg_key(l) is None or _route_id(l.get('route_id')) is None for l in legs):return []
    modes={l['mode'] for l in legs}
    if _bus_only_scope(planned) and modes!={'bus'}:return []
    if len(legs)==2 and modes!=set(MODES):
        if modes!={'bus'}:return []
        try:valid=_valid_same_stop_bus_transfer(planned,journey,legs)
        except (ValueError,TypeError,KeyError,OverflowError,OSError):return []
        if not valid:return []
    return legs


def _meta(planned, journey, mode):
    """The candidate and top-level schedule provenance must not disagree."""
    one = journey.get("evidence") if isinstance(journey, dict) else None
    two = planned.get("evidence") if isinstance(planned, dict) else None
    a = one.get(mode) if isinstance(one, dict) else None
    b = two.get(mode) if isinstance(two, dict) else None
    a = a if isinstance(a, dict) else {}
    b = b if isinstance(b, dict) else {}
    va, vb = _version(a.get("feed_version")), _version(b.get("feed_version"))
    ha, hb = _digest(a.get("sha256")), _digest(b.get("sha256"))
    if (not va or not vb or va != vb or not ha or not hb or ha != hb
            or a.get("mode") not in (None, mode) or b.get("mode") not in (None, mode)):
        return None
    return {"feed_version": va, "sha256": ha}


def _arrival(journey):
    """Use latest *door-to-door* window, never just final train/bus time."""
    window = journey.get("arrival_window")
    exact = _moment(journey.get("arrival"))
    if window is None:
        return exact
    if not isinstance(window, (list, tuple)) or len(window) != 2:
        return None
    low, high = map(_moment, window)
    if low is None or high is None or low > high:
        return None
    if exact is not None and (low != high or exact != high):
        return None
    return high


def _deadline(arrival, requested, deadline):
    if not requested:
        return "not_requested"
    if deadline is None or arrival is None:
        return "unknown"
    return "within_schedule_only" if arrival <= deadline else "after_schedule_only"


def _source(entry, now, age, strict_version, expected_version):
    if not isinstance(entry, dict):
        return "invalid_or_mismatched", None
    if entry.get("status") == "stale_or_future":
        return "stale_or_future", None
    if entry.get("status") != "fresh":
        return "unknown_source", None
    raw_version = entry.get("feed_version")
    version = _version(raw_version)
    if ((strict_version and (entry.get("version_matches") is not True or version != expected_version))
            or (not strict_version and (entry.get("version_matches") is False
                or (raw_version is not None and version != expected_version)))):
        return "source_version_mismatch", None
    stamp = _stamp(entry.get("timestamp"))
    if not _fresh(stamp, now, age):
        return "stale_or_future", None
    return "fresh", stamp


def _leg_evidence(planned, journey, leg, index, wrapper, now, live_requested):
    out = {"leg_index": index, "mode": leg["mode"], "route_id": leg["route_id"],
           "status": "not_checked", "disrupted": False, "source_timestamps": {},
           "matched_buses": None, "matching_advisories": None, "advisory_no_service": False}
    def result(status, **fields):
        return {**out, "status": status, **fields}
    if not live_requested:
        return out
    if wrapper is None:
        return out
    if (not isinstance(wrapper, dict) or wrapper.get("mode") != leg["mode"]
            or wrapper.get("route_id") != leg["route_id"]
            or wrapper.get("static_leg_key") != static_leg_key(leg)):
        return result("invalid_or_mismatched")
    safe = wrapper.get("evidence")
    if not isinstance(safe, dict):
        return result("unknown")
    status = safe.get("status")
    if not isinstance(status, str) or status not in EVIDENCE_STATES:
        return result("unknown")
    if status == "metro_no_service_advisory":
        # Derived memory-only label, never accepted as a provider claim.
        return result("invalid_or_mismatched")
    mode = leg["mode"]
    positive = BUS_POSITIVE if mode == "bus" else METRO_POSITIVE
    # An unknown result, protocol error or index mismatch cannot prove normal
    # operation or a cancellation. Preserve the controlled status only.
    if status not in positive:
        return result(status if status not in BUS_POSITIVE | METRO_POSITIVE else "invalid_or_mismatched")
    current = _meta(planned, journey, mode)
    if (not current or not current["feed_version"] or not current["sha256"]
            or safe.get("mode") != mode
            or _version(safe.get("static_feed_version")) != current["feed_version"]
            or _digest(safe.get("static_sha256")) != current["sha256"]):
        return result("source_version_mismatch")
    rows = safe.get("legs")
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
            or type(rows[0].get("leg_index")) is not int or rows[0]["leg_index"] != 0
            or rows[0].get("route_id") != leg["route_id"] or rows[0].get("status") != status):
        return result("invalid_or_mismatched")
    annotation = rows[0]
    age = BUS_MAX_AGE if mode == "bus" else METRO_MAX_AGE
    if not _fresh(safe.get("checked_at"), now, age):
        return result("stale_or_future")
    details = safe.get("source_details")
    if not isinstance(details, dict):
        return result("unknown_source")
    timestamps = {}
    if mode == "bus":
        health, stamp = _source(details.get("vehicle_positions"), now, age, True, current["feed_version"])
        if health != "fresh":
            return result(health)
        timestamps["vehicle_positions"] = stamp
        count = _count(annotation.get("matched_buses"))
        if status == "route_observed" and not _positive_int(count):
            return result("invalid_or_mismatched")
        if status == "no_matched_route_observed" and count != 0:
            return result("invalid_or_mismatched")
        if status in TRIP_STATES | DISRUPTIONS:
            update_health, update_stamp = _source(details.get("trip_updates"), now, age, True, current["feed_version"])
            if update_health != "fresh":
                return result(update_health)
            if abs(stamp - update_stamp) > BUS_MAX_AGE:
                return result("invalid_or_mismatched")
            timestamps["trip_updates"] = update_stamp
            if status in TRIP_STATES | {"provider_stop_skipped_reported"} and not _positive_int(count):
                return result("invalid_or_mismatched")
            if status == "provider_stop_skipped_reported" and "skipped" not in (
                    annotation.get("board_status"), annotation.get("alight_status")):
                return result("invalid_or_mismatched")
            if status == "board_prediction_available":
                board = _stamp(annotation.get("board_prediction"))
                if board is None:
                    return result("invalid_or_mismatched")
                if board < now:
                    status = "provider_matched_trip"
            if status == "leg_prediction_available":
                board, alight = (_stamp(annotation.get("board_prediction")),
                                  _stamp(annotation.get("alight_prediction")))
                if board is None or alight is None or alight < board:
                    return result("invalid_or_mismatched")
                if board < now or alight < now:
                    status = "provider_matched_trip"
        return result(status, disrupted=status in DISRUPTIONS,
                      source_timestamps=timestamps, matched_buses=count)
    health, stamp = _source(details.get("service_alerts"), now, age, False, current["feed_version"])
    if health != "fresh":
        return result(health)
    upstream = details.get("upstream")
    if (not isinstance(upstream, dict) or upstream.get("status") != "fresh"
            or not isinstance(upstream.get("timestamps"), list) or not upstream["timestamps"]
            or any(not _fresh(t, now, age) for t in upstream["timestamps"])):
        return result("unknown_upstream_freshness")
    timestamps = {"service_alerts": stamp, "oldest_upstream": min(upstream["timestamps"])}
    count = _count(annotation.get("matching_advisories"))
    if ((status == "relevant_advisory_observed" and not _positive_int(count))
            or (status == "no_relevant_advisory_observed" and count != 0)):
        return result("invalid_or_mismatched")
    effects = annotation.get("effect_counts")
    no_service = (isinstance(effects, dict) and _positive_int(effects.get("NO_SERVICE"))
                  and count is not None and effects["NO_SERVICE"] <= count)
    # This is a matching service advisory, not a live train observation or
    # verified cancellation of the exact dated trip.
    return result(status, source_timestamps=timestamps, matching_advisories=count,
                  advisory_no_service=bool(no_service))


def _candidate_live(rows):
    states = {r["status"] for r in rows}
    if any(r["disrupted"] for r in rows):
        return "confirmed_disrupted"
    if any(r.get("advisory_no_service") is True for r in rows):
        return "metro_no_service_advisory"
    if "relevant_advisory_observed" in states:
        return "metro_advisory"
    if states & TRIP_STATES:
        return "provider_trip"
    if "route_observed" in states:
        return "route_observed"
    if states == {"not_checked"}:
        return "not_checked"
    return "unknown"


def assess_point(planned, evidence_rows, arrive_by=None, *, checked_at=None,
                 live_requested=True, previous_summary=None):
    """Return ranked, evidence-scoped recommendations, without changing inputs."""
    planned = planned if isinstance(planned, dict) else {}
    raw_journeys = planned.get("journeys")
    journeys = raw_journeys if isinstance(raw_journeys, list) else []
    partial = isinstance(planned.get("coverage"), dict) and planned["coverage"].get("search_truncated") is True
    deadline_raw = arrive_by if arrive_by is not None else planned.get("arrive_by")
    requested = deadline_raw is not None
    deadline = _moment(deadline_raw)
    now = _stamp(checked_at)
    # Deduplicate by candidate/leg, reject ambiguous associations even when
    # one of the duplicate statements sounds favorable.
    by_slot = {}
    duplicates = set()
    if live_requested and isinstance(evidence_rows, list):
        for row in evidence_rows[:36]:
            if not isinstance(row, dict):
                continue
            c, l = row.get("candidate_index"), row.get("leg_index")
            if type(c) is not int or type(l) is not int or c < 0 or l < 0:
                continue
            key = (c, l)
            if key in by_slot or key in duplicates:
                duplicates.add(key)
                by_slot.pop(key, None)
            else:
                by_slot[key] = row
    assessments = []
    for i, journey in enumerate(journeys[:6]):
        legs = _legs(journey,planned)
        if not legs:
            continue
        latest = _arrival(journey)
        rows = []
        for n, leg in enumerate(legs):
            wrapper = {} if (i, n) in duplicates else by_slot.get((i, n))
            rows.append(_leg_evidence(planned, journey, leg, n, wrapper, now, live_requested))
        same_stop=(len(legs)==2 and all(l["mode"]=="bus" for l in legs))
        assessments.append({"index": i, "deadline_status": _deadline(latest, requested, deadline),
                            "arrival_latest": latest.isoformat() if latest else None,
                            "live_state": _candidate_live(rows),
                            "disrupted": any(row["disrupted"] for row in rows),
                            "advisory_no_service": any(row["advisory_no_service"] for row in rows),
                            "route_signature": [{"mode": l["mode"], "route_id": l["route_id"]} for l in legs],
                            "leg_evidence": rows,**({"same_stop_transfer":True,"transfer_buffer_seconds":journey["transfer"]["buffer_seconds"],"live_transfer_verified":False} if same_stop else {})})
    # Work only with a known static arrival bound when recommending.
    def rank(row):
        arrival = _moment(row["arrival_latest"])
        return (arrival is None, arrival or datetime.max.replace(tzinfo=timezone.utc),
                row["index"])
    ordered = sorted(assessments, key=rank)
    static_best = ordered[0] if ordered else None
    fitting = [a for a in ordered if a["deadline_status"] == "within_schedule_only"]
    feasible = fitting if fitting else [a for a in ordered if a["arrival_latest"] is not None
                                         and not requested]
    def available_option(a):
        return not a["disrupted"] and not a["advisory_no_service"]
    viable = [a for a in feasible if available_option(a)]
    later = [a for a in ordered if a["arrival_latest"] is not None and available_option(a)]
    selected = viable[0] if viable else None
    inspection = selected or (later[0] if later else static_best)

    def decision(state, severity, title, reason, next_step):
        if (selected or inspection or {}).get("same_stop_transfer") is True:
            reason += " The same indexed bus stop connection uses a conservative scheduled wait buffer. Individual leg evidence does not verify actual boarding or a live transfer; observed bus counts can overlap and are not added."
        if partial:
            reason += " Search stopped at its work/time budget; other supported routes may exist."
        answer = {"state": state, "severity": severity, "title": title,
                  "reason": reason, "next_step": next_step,
                  "recommended_index": selected["index"] if selected else None,
                  "schedule_best_index": static_best["index"] if static_best else None,
                  "inspection_index": inspection["index"] if inspection else None,
                  "candidate_assessments": assessments,
                  "deadline_status": selected["deadline_status"] if selected else (
                      static_best["deadline_status"] if static_best else
                      ("unknown" if requested else "not_requested")),
                  "search_truncated": partial}
        # History is an independent presentation layer, never a rank signal.
        if previous_summary is not None:
            answer["history_note"] = "Earlier saved checks are historical only; they do not establish current service."
        return answer

    if not static_best:
        return decision("partial_search_no_option" if partial else "no_supported_journey", "warn",
                        "No option found within search budget" if partial else "No supported journey found",
                        "The available static schedules and mapped pedestrian network did not establish a qualifying journey.",
                        "Try another nearby public point or departure. No missing route or walk is guessed.")
    if (selected is None and requested and deadline is not None and not fitting and later
            and any(a["deadline_status"] == "after_schedule_only" for a in later)):
        return decision("deadline_estimated_missed", "warn", "Estimated arrival misses your deadline",
                        "No unreported-disrupted option with a known latest schedule and mapped-walk arrival fits the requested deadline. The late option is for inspection, not a recommendation.",
                        "Try an earlier departure or other supported option; do not rely on a late estimate.")
    if selected is None:
        blocked = feasible or ordered
        has_bus_disruption = any(a["disrupted"] for a in blocked)
        has_metro_no_service = any(a["advisory_no_service"] for a in blocked)
        if has_bus_disruption and (static_best["disrupted"] or not has_metro_no_service):
            return decision("confirmed_disruption_no_feasible_alternative", "warn",
                            "Provider reports disruption; no feasible alternative verified",
                            "Fresh, matched provider evidence marks a dated bus trip canceled or a boarding/alighting stop skipped. No other schedule candidate without reported disruption or a matching no-service advisory fits the timing constraint.",
                            "Do not rely on the disrupted itinerary; check the operator or try another departure.")
        if has_metro_no_service:
            return decision("metro_no_service_advisory_no_feasible_alternative", "warn",
                            "Matching metro no-service advisory; no feasible alternative verified",
                            "A fresh mirrored operator advisory reporting NO_SERVICE overlaps an indexed metro leg. It is not an exact-trip cancellation or live train observation; no other schedule candidate without a reported disruption or matching no-service advisory fits the timing constraint.",
                            "Review the operator notice and try another departure or route; do not rely on this affected option.")
    if selected is None:
        return decision("no_supported_journey", "warn", "No timing-supported option",
                        "A valid door-to-door arrival bound or requested timing constraint could not be established for the candidate.",
                        "Try another departure and verify the operator's current information.")
    if static_best["disrupted"] and selected["index"] != static_best["index"]:
        return decision("alternative_recommended", "warn", "Consider the next supported schedule option",
                        "The fastest published schedule candidate has a fresh matched provider cancellation or skipped stop. This alternative has not been reported disrupted and fits the available schedule constraint, but its service is not confirmed.",
                        "Check current service, station entry and transfer access before relying on the alternative.")
    if static_best["advisory_no_service"] and selected["index"] != static_best["index"]:
        return decision("alternative_due_to_advisory", "warn", "Consider another supported schedule option",
                        "The fastest schedule candidate overlaps a fresh mirrored metro NO_SERVICE advisory. The notice is not a verified exact-train cancellation. This alternative has no reported disruption or matching no-service advisory and fits the available schedule constraint, but service remains unverified.",
                        "Review the operator notice and check actual service and access before relying on the alternative.")
    timing = (" The latest published schedule and mapped-walk estimate fits your deadline, not a guarantee."
              if requested else "")
    if selected["live_state"] == "metro_advisory":
        notice = (" A matching notice reports NO_SERVICE; review its scope and time before travel."
                  if any(r["advisory_no_service"] for r in selected["leg_evidence"]) else "")
        return decision("metro_advisory_observed", "warn", "Relevant metro service advisory",
                        "A fresh mirrored operator advisory matches a selected leg. It is not a live train position, ETA, or verified exact-trip cancellation." + notice + timing,
                        "Review the operator notice and current access before relying on the schedule.")
    if selected["live_state"] == "provider_trip":
        return decision("provider_trip_evidence", "info", "Provider-matched trip evidence available",
                        "Fresh dated-trip evidence was associated with at least one bus leg. Any provider endpoint prediction is only a community estimate; no live door-to-door ETA or transfer is verified." + timing,
                        "Recheck actual departure and leave time for walking and station access.")
    if selected["live_state"] == "route_observed":
        return decision("route_observed", "info", "Route-associated bus observations available",
                        "Fresh positions match at least one selected route, not the exact scheduled trip or remaining legs. No boarding, punctuality or transfer is verified." + timing,
                        "Check the operator before travel and allow extra time.")
    if not live_requested:
        return decision("schedule_only", "info", "Conditional schedule and mapped-walk estimate",
                        "Current service has not been checked. The itinerary is supported by static schedules and mapped outdoor paths; internal station access and travel times remain unverified." + timing,
                        "Check operator information and station access before travel.")
    return decision("live_evidence_unknown", "warn", "Current service not established",
                    "Fresh evidence was unavailable, incomplete, stale, unmatched or not checked. No matching bus or advisory is not proof of failure or normal service." + timing,
                    "Refresh evidence, check the operator and allow extra time.")


def static_candidate_key(journey):
    """Opaque static candidate identity; never persist raw trip/stop IDs."""
    if not isinstance(journey,dict):return None
    legs=journey.get('legs')
    if not isinstance(legs,list) or not 1<=len(legs)<=2:return None
    keys=[static_leg_key(x) for x in legs]
    if any(k is None for k in keys):return None
    bounds=_timed_bounds(journey,'arrival')
    if bounds is None:return None
    try:
        times=[t.astimezone(timezone.utc).isoformat() for t in bounds]
        payload=[keys,times]
        if len(legs)==2 and all(l.get('mode')=='bus' for l in legs):
            tr=journey.get('transfer')
            if not isinstance(tr,dict) or tr.get('kind')!='same_stop_wait':return None
            wait,buffer=tr.get('actual_minimum_wait_seconds'),tr.get('buffer_seconds')
            start,end=_moment(tr.get('departure')),_moment(tr.get('arrival'))
            if type(wait) is not int or type(buffer) is not int or buffer<300 or wait<buffer or start is None or end is None or (end-start).total_seconds()!=wait:return None
            payload.append(['same_stop_wait',tr.get('basis'),buffer,wait,start.astimezone(timezone.utc).isoformat(),end.astimezone(timezone.utc).isoformat()])
        return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')).hexdigest()
    except (ValueError,TypeError,OverflowError,OSError):return None


def build_memory_summary(planned, decision, checked_at, scope_key=None, *, allow_bus_scope=False):
    """Allowlisted derived history only; no positions, trips, stops or ETAs."""
    planned=planned if isinstance(planned,dict) else {}
    if type(allow_bus_scope) is not bool:raise ValueError('Invalid saved bus scope authorization.')
    cov=planned.get('coverage');cov=cov if isinstance(cov,dict) else {}
    bus_scope=planned.get('network')=='bus_only' or cov.get('network_scope')=='bus_only'
    transfers=planned.get('bus_transfers')
    candidate_keys=[]
    if bus_scope:
        if (not allow_bus_scope or planned.get('network')!='bus_only' or cov.get('network_scope')!='bus_only'
                or type(transfers) is not int or transfers not in (0,1)
                or type(cov.get('max_bus_transfers')) is not int or cov['max_bus_transfers']!=transfers
                or type(cov.get('search_truncated')) is not bool):
            raise ValueError('Bus-only planning is transient unless an exact saved network and transfer scope is authorized.')
    elif transfers not in (None,0):
        raise ValueError('Unexpected explicit bus transfer scope.')
    decision=decision if isinstance(decision,dict) else {}
    rows=decision.get('candidate_assessments');rows=rows if isinstance(rows,list) else []
    if bus_scope:
        journeys=planned.get('journeys');idx=decision.get('recommended_index')
        if (not isinstance(journeys,list) or len(journeys)>6 or len(rows)!=len(journeys)
                or decision.get('state') not in STATES
                or (idx is not None and (type(idx) is not int or not 0<=idx<len(journeys)))):
            raise ValueError('Saved bus candidate scope cannot be verified.')
        seen=set()
        for row in rows:
            i=row.get('index') if isinstance(row,dict) else None
            if type(i) is not int or not 0<=i<len(journeys) or i in seen:raise ValueError('Invalid or conflicting saved bus candidate.')
            seen.add(i);j=journeys[i];legs=_legs(j,planned)
            if (not legs or any(l['mode']!='bus' for l in legs) or len(legs)>1+transfers
                    or j.get('mode')!='bus' or type(j.get('transfers')) is not int or j['transfers']!=len(legs)-1
                    or (len(legs)==1 and j.get('transfer') is not None) or _meta(planned,j,'bus') is None
                    or row.get('route_signature')!=[{'mode':'bus','route_id':l['route_id']} for l in legs]):
                raise ValueError('Saved bus candidate does not match its exact static scope.')
            key=static_candidate_key(j)
            if key is None:raise ValueError('Saved bus candidate identity could not be verified.')
            candidate_keys.append(key)
    recommended = next((r for r in rows if isinstance(r, dict)
                        and type(decision.get("recommended_index")) is int
                        and r.get("index") == decision["recommended_index"]), None)
    signature = recommended.get("route_signature", []) if recommended else []
    signature = signature if isinstance(signature, list) else []
    modes, route_ids = [], []
    for entry in signature[:2]:
        if not isinstance(entry, dict) or entry.get("mode") not in MODES or not _route_id(entry.get("route_id")):
            modes, route_ids = [], []
            break
        modes.append(entry["mode"])
        route_ids.append(entry["route_id"])
    recommendation = (modes[0] if len(modes) == 1 else "mixed" if len(modes) == 2 and set(modes) == set(MODES) else "none")
    if bus_scope and modes==["bus","bus"] and transfers==1:recommendation="bus"
    if recommendation == "none":
        modes, route_ids = [], []
    feed_hashes = {}
    meta = planned.get("evidence")
    if isinstance(meta, dict):
        for mode in MODES:
            entry = meta.get(mode)
            digest = _digest(entry.get("sha256")) if isinstance(entry, dict) else None
            if digest:
                feed_hashes[mode] = digest
    if bus_scope:
        bus_meta=meta.get('bus') if isinstance(meta,dict) else None
        if (not isinstance(bus_meta,dict) or 'metro' in meta or set(feed_hashes)!={'bus'}
                or not _version(bus_meta.get('feed_version')) or bus_meta.get('mode') not in (None,'bus')):
            raise ValueError('Saved bus schedule source could not be verified.')
    graph_hash = _digest(planned.get("walk_graph_sha256"))
    if graph_hash is None:
        journeys = planned.get("journeys")
        hashes = set()
        if isinstance(journeys, list):
            for journey in journeys[:6]:
                for walk in journey.get("walks", []) if isinstance(journey, dict) and isinstance(journey.get("walks"), list) else []:
                    proof = walk.get("evidence") if isinstance(walk, dict) else None
                    if isinstance(proof, dict) and _digest(proof.get("sha256")):
                        hashes.add(_digest(proof["sha256"]))
        if len(hashes) == 1:
            graph_hash = next(iter(hashes))
    if bus_scope and graph_hash is None: raise ValueError("Saved bus walking source could not be verified.")
    timestamps = {}
    statuses = set()
    counts = dict.fromkeys(COUNT_KEYS, 0)
    valid_rows = [x for x in rows[:6] if isinstance(x, dict)]
    counts["candidate_count"] = len(valid_rows)
    counts["disrupted_candidates"] = sum(x.get("disrupted") is True for x in valid_rows)
    counts["advisory_no_service_candidates"] = sum(x.get("advisory_no_service") is True for x in valid_rows)
    counts["deadline_fitting_candidates"] = sum(x.get("deadline_status") == "within_schedule_only" for x in valid_rows)
    checked_stamp = _stamp(checked_at)
    for candidate in valid_rows:
        evidence = candidate.get("leg_evidence")
        for r in evidence[:2] if isinstance(evidence, list) else []:
            if not isinstance(r, dict):
                continue
            raw_state = r.get("status")
            state = raw_state if isinstance(raw_state, str) and raw_state in EVIDENCE_STATES else "unknown"
            statuses.add(state)
            if r.get("advisory_no_service") is True and state == "relevant_advisory_observed":
                statuses.add("metro_no_service_advisory")
            counts["checked_legs"] += state != "not_checked"
            counts["unknown_legs"] += state not in ({"route_observed", "relevant_advisory_observed"} | TRIP_STATES | DISRUPTIONS)
            counts["confirmed_disruption_legs"] += r.get("disrupted") is True
            # Multiple candidate checks can match the same buses. Persist
            # the maximum reported count of any check, not a fictitious
            # unique total over duplicated route observations.
            for key in ("matched_buses", "matching_advisories"):
                counts[key] = max(counts[key], _count(r.get(key)) or 0)
            source = r.get("source_timestamps")
            if isinstance(source, dict):
                for key in SOURCE_KEYS:
                    if bus_scope and key not in ("vehicle_positions","trip_updates"):continue
                    stamp = _stamp(source.get(key))
                    if stamp is not None and checked_stamp is not None and stamp <= checked_stamp:
                        choose = min if key == "oldest_upstream" else max
                        timestamps[key] = choose(stamp, timestamps.get(key, stamp))
    status = decision.get("deadline_status")
    raw_state = decision.get("state")
    out = {"decision_state": raw_state if isinstance(raw_state, str) and raw_state in STATES else "no_supported_journey",
           "recommendation": recommendation, "route_ids": route_ids, "modes": modes,
           "feed_sha256": feed_hashes, "source_timestamps": timestamps,
           "deadline_status": status if isinstance(status, str) and status in DEADLINES else "unknown",
           "evidence_statuses": sorted(statuses), "counts": counts}
    if graph_hash:
        out["walk_graph_sha256"] = graph_hash
    scope = _digest(scope_key)
    departure = _moment(planned.get("depart_at"))
    raw_deadline = planned.get("arrive_by")
    due = _moment(raw_deadline)
    if scope and departure is not None and (raw_deadline is None or due is not None):
        parts=[scope,departure.astimezone(timezone.utc).isoformat(),due.astimezone(timezone.utc).isoformat() if due else None]
        if bus_scope:parts.extend(['bus_only',transfers])
        out['scope_key']=hashlib.sha256(json.dumps(parts,separators=(',',':')).encode('ascii')).hexdigest()
    if bus_scope:
        if 'scope_key' not in out:raise ValueError('Saved bus dated revision scope could not be verified.')
        out.update(network='bus_only',bus_transfers=transfers,search_truncated=cov['search_truncated'],
                   candidate_scope_key=hashlib.sha256(json.dumps([out['scope_key'],sorted(candidate_keys)],separators=(',',':')).encode('ascii')).hexdigest())
    stamp = _stamp(checked_at)
    if stamp:
        out["checked_at"] = stamp
    return out


def compare_memory(previous, current, *, same_profile=False):
    """Compare derived records only within the same saved scope and feed graph.

    Caller may set same_profile=True if revision-scoped storage has already
    guaranteed the identity; otherwise explicit matching scope hashes required.
    """
    def summary(value):
        if not isinstance(value, dict):
            return {}
        nested = value.get("summary")
        return nested if isinstance(nested, dict) else value
    a, b = summary(previous), summary(current)
    def public_signature(row):
        modes, ids = row.get("modes"), row.get("route_ids")
        if (not isinstance(modes, list) or not isinstance(ids, list)
                or len(modes) != len(ids) or len(modes) > 2
                or any(mode not in MODES or not _route_id(route) for mode, route in zip(modes, ids))):
            return []
        return [{"mode": mode, "route_id": route} for mode, route in zip(modes, ids)]

    def result(comparable, changes, reason):
        out = {"comparable": comparable, "changed": bool(changes),
               "changes": changes, "recommendation_changed": bool(set(changes) & {"recommendation", "route_signature"}),
               "evidence_changed": bool(set(changes) & {"evidence_statuses", "evidence_counts"}),
               "deadline_changed": "deadline_status" in changes,
               "reason": reason,
               "historical_note": "Earlier observations are historical only, not current service or arrival evidence."}
        if comparable:
            out["previous_route_signature"] = public_signature(a)
            out["current_route_signature"] = public_signature(b)
        return out
    if not a or not b:
        return result(False, [], "No earlier comparable check.")
    def network_scope(row):
        if 'network' not in row:
            return ('bus_metro',0) if not any(k in row for k in ('bus_transfers','candidate_scope_key','search_truncated')) else None
        t=row.get('bus_transfers')
        if row.get('network')!='bus_only' or type(t) is not int or t not in (0,1):return None
        sig=public_signature(row);rec=row.get('recommendation')
        if rec=='none':
            if row.get('modes')!=[] or row.get('route_ids')!=[]:return None
        elif rec=='bus':
            if not 1<=len(sig)<=1+t or any(x['mode']!='bus' for x in sig):return None
        else:return None
        return ('bus_only',t)
    na,nb=network_scope(a),network_scope(b)
    if na is None or nb is None or na!=nb:return result(False,[], 'Saved network or bus transfer preference could not be matched.')
    explicit_bus=na[0]=='bus_only'
    sa, sb = _digest(a.get("scope_key")), _digest(b.get("scope_key"))
    if explicit_bus and (not sa or not sb):return result(False,[], 'Saved bus dated revision scope could not be matched.')
    if ((sa or sb) and (not sa or not sb or sa != sb)) or (not sa and not sb and not same_profile):
        return result(False, [], "Saved journey scope or revision could not be matched.")
    required_modes=('bus',) if explicit_bus else MODES
    def hashes(row):
        f=row.get('feed_sha256')
        if not isinstance(f,dict) or (explicit_bus and set(f)!={'bus'}):return {}
        return {m:_digest(f.get(m)) for m in required_modes}
    ha,hb=hashes(a),hashes(b)
    ga,gb=_digest(a.get('walk_graph_sha256')),_digest(b.get('walk_graph_sha256'))
    if ha!=hb or not all(ha.get(m) for m in required_modes) or not ga or ga!=gb:
        return result(False,[], 'Schedule or mapped-walk source versions changed or were not verified.')
    if explicit_bus:
        ca,cb=_digest(a.get('candidate_scope_key')),_digest(b.get('candidate_scope_key'))
        ta,tb=a.get('search_truncated'),b.get('search_truncated')
        ac,bc=a.get('counts'),b.get('counts')
        n1=_count(ac.get('candidate_count')) if isinstance(ac,dict) else None
        n2=_count(bc.get('candidate_count')) if isinstance(bc,dict) else None
        if not ca or not cb or type(ta) is not bool or type(tb) is not bool or n1 is None or n2 is None:
            return result(False,[], 'Saved bus bounded candidate coverage could not be verified.')
        if ca!=cb or ta!=tb or n1!=n2:
            return result(False,['search_coverage'], 'The bounded candidate set or partial-search coverage changed; this is not evidence of a live service change.')
        ats,bts=a.get('source_timestamps',{}),b.get('source_timestamps',{})
        if not isinstance(ats,dict) or not isinstance(bts,dict) or any(k not in ('vehicle_positions','trip_updates') for k in {*ats,*bts}) or any(type(v) is not int or _stamp(v) is None for v in [*ats.values(),*bts.values()]):
            return result(False,[], 'Saved bus source timestamps could not be verified.')
        if any(k in ats and v<ats[k] for k,v in bts.items()):
            return result(False,['source_timestamp_regressed'], 'At least one source snapshot moved backwards; this does not establish a newer service change.')
    fields = ("decision_state", "recommendation", "deadline_status", "evidence_statuses")
    changes = [name for name in fields if a.get(name) != b.get(name)]
    signature_a = (a.get("modes"), a.get("route_ids"))
    signature_b = (b.get("modes"), b.get("route_ids"))
    if signature_a != signature_b:
        changes.append("route_signature")
    # Timestamp-only changes are routine refreshes. Derived status/check
    # counts can change while a recommendation remains unchanged. Do not
    # compare bus counts as unique vehicles across different route signatures.
    ca, cb = a.get("counts"), b.get("counts")
    if isinstance(ca, dict) and isinstance(cb, dict):
        relevant = ("confirmed_disruption_legs", "checked_legs", "unknown_legs", "disrupted_candidates",
                    "advisory_no_service_candidates")
        if signature_a == signature_b:
            relevant += ("matched_buses", "matching_advisories")
        def different(key):
            left, right = _count(ca.get(key)), _count(cb.get(key))
            # Missing optional fields in an older summary are unknown, not
            # evidence of a change to/from zero.
            return left is not None and right is not None and left != right
        if any(different(k) for k in relevant):
            changes.append("evidence_counts")
        if different("candidate_count"):
            changes.append("search_coverage")
    return result(True, changes, "Derived recommendation or evidence changed." if changes
                  else "No meaningful derived change between the saved checks.")
