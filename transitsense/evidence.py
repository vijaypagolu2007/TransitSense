"""Conservative live annotations for already-indexed static journeys.

Reclaim.city city bus trips are provider heuristic matches, not confirmed bus
identities; metro feeds contain advisories, not train positions or ETAs. This
module never changes a static itinerary or persists raw source material.
"""
from datetime import date, datetime
from collections import Counter, defaultdict
import re
import sqlite3

from .live import (BUS_BASE, METRO_BASE, BUS_MAX_AGE, METRO_MAX_AGE, CREDIT,
                   get_json, now_epoch, fresh, header, entities, inside, integer)
from .source_health import MAX_ENTITIES, canonical_epoch

POSITIONS = BUS_BASE + "vehicle_positions.json"
UPDATES = BUS_BASE + "trip_updates.json"
METRO_STATUS = METRO_BASE + "status.json"
METRO_ALERTS = METRO_BASE + "service_alerts.json"
SOURCES = (POSITIONS, UPDATES, METRO_STATUS, METRO_ALERTS)
PREDICTION_HORIZON = 4 * 3600

BUS_LIMITATION = ("Community-feed city trip matches and predictions are heuristic. "
                  "A route observation does not verify this itinerary, transfer, "
                  "departure, arrival or actual service availability.")
METRO_LIMITATION = ("Only community-mirrored operator service advisories are available. "
                    "No matching notice observed is not proof of normal operation; "
                    "there are no live train ETAs.")
_EFFECTS = {"NO_SERVICE", "REDUCED_SERVICE", "SIGNIFICANT_DELAYS", "DETOUR",
            "ADDITIONAL_SERVICE", "MODIFIED_SERVICE", "OTHER_EFFECT",
            "UNKNOWN_EFFECT", "STOP_MOVED", "NO_EFFECT", "ACCESSIBILITY_ISSUE"}
_VERSION = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _text(value):
    return value if isinstance(value, str) and value else None


def _version(value):
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


def _relationship(value, accepted=(None, "SCHEDULED", 0)):
    # ProtoJSON enums use known symbolic names or integer values (not
    # float/bool). Enforce the same rules for all consumers of bus evidence.
    return (value is None or type(value) in (int, str)) and value in accepted


def _canonical_uint(value, maximum=2**32 - 1):
    # ProtoJSON also permits decimal strings for integer fields; disallow
    # scientific notation, floats, Unicode digits, booleans and overflow.
    if type(value) is int:
        n = value
    elif isinstance(value, str) and 1 <= len(value) <= 10 and value.isascii() and value.isdecimal():
        n = int(value)
    else:
        return None
    return n if 0 <= n <= maximum else None


def _epoch(value):
    """Parse an ISO timetable time only when its timezone is explicit."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return int(parsed.timestamp()) if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _service_day(value):
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
        return day
    except ValueError:
        return None


def _clock_secs(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"([0-9]+):([0-5][0-9]):([0-5][0-9])", value)
    if not match:
        return None
    try:
        h, m, s = map(int, match.groups())
        return h * 3600 + m * 60 + s
    except ValueError:
        return None


def _point_window(leg):
    departure, arrival = _epoch(leg.get("departure")), _epoch(leg.get("arrival"))
    if departure is None:
        window = leg.get("departure_window")
        if isinstance(window, (list, tuple)) and len(window) == 2:
            departure = _epoch(window[0])
    if arrival is None:
        window = leg.get("arrival_window")
        if isinstance(window, (list, tuple)) and len(window) == 2:
            arrival = _epoch(window[1])
    return (departure, arrival) if departure is not None and arrival is not None and departure <= arrival else None


def _active(conn, service, day):
    key = day.strftime("%Y%m%d")
    overrides = {x[0] for x in conn.execute(
        "SELECT exception_type FROM calendar_dates WHERE service_id=? AND date=?",
        (service, key))}
    if 2 in overrides:
        return False
    if 1 in overrides:
        return True
    row = conn.execute(
        "SELECT monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date "
        "FROM calendar WHERE service_id=?", (service,)).fetchone()
    return bool(row and row[7] <= key <= row[8] and row[day.weekday()] == 1)


def _indexed_leg(conn, leg):
    """Never infer a match from display names or stop proximity."""
    if not isinstance(leg, dict):
        return None
    trip, route = _text(leg.get("trip_id")), _text(leg.get("route_id"))
    from_stop, to_stop = _text(leg.get("from_stop_id")), _text(leg.get("to_stop_id"))
    seq1, seq2 = integer(leg.get("from_sequence")), integer(leg.get("to_sequence"))
    day = _service_day(leg.get("service_date"))
    window = _point_window(leg)
    if not all((trip, route, from_stop, to_stop, day, window)) or seq1 is None or seq2 is None or seq1 >= seq2:
        return None
    row = conn.execute("SELECT route_id,service_id,direction_id FROM trips WHERE trip_id=?",
                       (trip,)).fetchone()
    if not row or row[0] != route or not _active(conn, row[1], day):
        return None
    if leg.get("direction_id") is not None and integer(leg["direction_id"]) != row[2]:
        return None
    path = conn.execute(
        "SELECT st.sequence,st.stop_id,s.parent_station FROM stop_times st "
        "JOIN stops s ON s.stop_id=st.stop_id "
        "WHERE st.trip_id=? AND st.sequence BETWEEN ? AND ? ORDER BY st.sequence",
        (trip, seq1, seq2)).fetchall()
    if (not path or path[0][0] != seq1 or path[0][1] != from_stop
            or path[-1][0] != seq2 or path[-1][1] != to_stop):
        return None
    first = conn.execute("SELECT departure FROM stop_times WHERE trip_id=? ORDER BY sequence LIMIT 1",
                         (trip,)).fetchone()
    path_ids = {p[1] for p in path} | {p[2] for p in path if p[2]}
    occurrences = defaultdict(set)
    for sid, sequence in conn.execute("SELECT stop_id,sequence FROM stop_times WHERE trip_id=? "
                                      "AND stop_id IN (?,?)", (trip, from_stop, to_stop)):
        occurrences[sid].add(sequence)
    is_frequency = conn.execute("SELECT 1 FROM frequencies WHERE trip_id=? LIMIT 1",
                                (trip,)).fetchone() is not None
    return {"trip": trip, "route": route, "day": day.strftime("%Y%m%d"),
            "direction": row[2], "start_time": first[0] if first else None,
            "board": (seq1, from_stop, occurrences[from_stop]),
            "alight": (seq2, to_stop, occurrences[to_stop]),
            "path": path_ids, "window": window, "is_frequency": is_frequency}


def _header_info(data, now, limit, version, *, bus_snapshot=False):
    out = {"status": "unknown_source", "timestamp": None, "age_seconds": None,
           "feed_version": None, "version_matches": None}
    if not isinstance(data, dict):
        return out
    try:
        stamp, reported = header(data)
        rows = entities(data)
        if bus_snapshot and ("entity" not in data or len(rows) > MAX_ENTITIES
                             or canonical_epoch(data["header"].get("timestamp")) != stamp):
            raise ValueError("Malformed bus snapshot")
    except (ValueError, TypeError):
        return out | {"status": "malformed_source"}
    seen_version = _version(reported)
    matches = (seen_version == version) if seen_version and version else None
    return {"status": "fresh" if fresh(stamp, now, limit) else "stale_or_future",
            "timestamp": stamp, "age_seconds": now - stamp,
            "feed_version": seen_version, "version_matches": matches}


def _vehicle_key(entity, value):
    vehicle = value.get("vehicle")
    explicit = _text(vehicle.get("id")) if isinstance(vehicle, dict) else None
    return explicit, explicit or _text(entity.get("id"))


def _desc(value):
    """Trim raw descriptors to internally needed values, never export them."""
    if not isinstance(value, dict):
        return None
    keys = ("tripId", "routeId", "startDate", "startTime",
            "directionId", "scheduleRelationship")
    if any(isinstance(value.get(k), (dict, list)) for k in keys):
        return None
    return {key: value.get(key) for key in keys}


def _descriptor_matches(desc, leg):
    if not desc or desc["tripId"] != leg["trip"] or desc["routeId"] != leg["route"] or desc["startDate"] != leg["day"]:
        return False
    if desc["directionId"] is not None:
        direction = _canonical_uint(desc["directionId"], 1)
        if leg["direction"] is None or direction != leg["direction"]:
            return False
    if desc["startTime"] is not None and (leg["start_time"] is None or _clock_secs(desc["startTime"]) != leg["start_time"]):
        return False
    return True


def _positions(data, now):
    """Dedupe ephemeral vehicle keys; discard conflicting route assignments."""
    known, conflict = {}, set()
    for entity in entities(data):
        if not isinstance(entity, dict) or entity.get("isDeleted", False) is not False:
            continue
        vehicle = entity.get("vehicle")
        if not isinstance(vehicle, dict):
            continue
        stamp = canonical_epoch(vehicle.get("timestamp"))
        if not fresh(stamp, now):
            continue
        point = vehicle.get("position")
        if not isinstance(point, dict) or not inside(point):
            continue
        desc = _desc(vehicle.get("trip"))
        if (not desc or not _text(desc["tripId"]) or not _text(desc["routeId"])
                or not _relationship(desc["scheduleRelationship"])
                or (desc["directionId"] is not None
                    and _canonical_uint(desc["directionId"], 1) is None)):
            continue
        explicit, key = _vehicle_key(entity, vehicle)
        if not key:
            continue
        if key in known and known[key][1] != desc:
            conflict.add(key)
        elif key in known:
            # Duplicate agreeing reports cannot make a matched observation newer.
            stamp = min(stamp, known[key][2])
        known[key] = (explicit, desc, stamp)
    return [value for key, value in known.items() if key not in conflict]


def _endpoint_update(times, endpoint, event_field, now):
    """Return endpoint prediction and a failure classification, if present.

    A unique stop ID may stand in for a missing sequence; repeated stop IDs
    require the exact sequence. A sequence and stop ID, if both supplied,
    must agree. No delay-only or inferred arrival/departure is promoted.
    """
    seq, stop_id, occurrences = endpoint
    matched = []
    ambiguous = False
    for update in times:
        if not isinstance(update, dict):
            continue
        raw_seq, sid = update.get("stopSequence"), update.get("stopId")
        sequence = _canonical_uint(raw_seq)
        if raw_seq is not None and sequence is None:
            if sid == stop_id:
                ambiguous = True
            continue
        if sequence == seq:
            # The indexed stop ID is already known from the exact sequence.
            if sid is not None and sid != stop_id:
                ambiguous = True
                continue
        elif sequence is not None:
            # Legitimate other occurrences of a loop stop are not this leg.
            if sid == stop_id and sequence not in occurrences:
                ambiguous = True
            continue
        elif sid == stop_id and len(occurrences) == 1:
            pass
        elif sid == stop_id:
            ambiguous = True
            continue
        else:
            continue
        relationship = update.get("scheduleRelationship")
        if _relationship(relationship, ("SKIPPED", 1)):
            matched.append((None, "skipped"))
            continue
        if not _relationship(relationship):
            matched.append((None, "no_data"))
            continue
        event = update.get(event_field)
        timestamp = canonical_epoch(event.get("time")) if isinstance(event, dict) else None
        if timestamp is None or not now <= timestamp <= now + PREDICTION_HORIZON:
            matched.append((None, "no_future_prediction"))
        else:
            matched.append((timestamp, "estimated"))
    if ambiguous or len(set(matched)) > 1:
        return None, "conflicting_or_ambiguous_stop_update"
    return matched[0] if matched else (None, "no_matching_stop_update")


def _bus_leg(leg, positions, updates, now, details):
    pos_info, upd_info = details["vehicle_positions"], details["trip_updates"]
    base = {"route_id": leg["route"], "matched_buses": None,
            "board_prediction": None, "alight_prediction": None,
            "status": "unknown_source", "reason": ""}
    if pos_info["status"] != "fresh":
        return base | {"reason": "No fresh, well-formed vehicle position snapshot."}
    if pos_info["version_matches"] is not True:
        return base | {"status": "source_version_mismatch",
                       "reason": "The vehicle feed version could not be matched to this schedule index."}
    route_positions = [(row[0], row[1], row[2] if len(row)==3 else None)
                       for row in positions if row[1]["routeId"] == leg["route"]]
    base["matched_buses"] = len(route_positions)
    if route_positions and all(type(stamp) is int for _,_,stamp in route_positions):
        # Derived age floor only; no vehicle keys, coordinates or raw rows.
        base["minimum_evidence_timestamp"] = min(stamp for _, _, stamp in route_positions)
    base["status"] = "route_observed" if route_positions else "no_matched_route_observed"
    base["reason"] = ("Fresh positions were associated with this route, not necessarily this trip."
                      if route_positions else "No qualifying route observations; service availability is unknown.")
    if leg["is_frequency"]:
        return base | {"reason": base["reason"] + " Frequency trip instances cannot be uniquely bound to this itinerary."}
    if (upd_info["status"] != "fresh" or upd_info["version_matches"] is not True
            or abs(pos_info["timestamp"] - upd_info["timestamp"]) > BUS_MAX_AGE):
        return base | {"reason": base["reason"] + " Trip updates are stale, unsynchronized, unavailable or version-unmatched."}

    exact = [(key, desc, stamp) for key, desc, stamp in route_positions
             if _descriptor_matches(desc, leg)]
    matching = []
    matching_stamps = []
    cancellation_stamps = []
    scheduled = False
    uncertain_cancellation = False
    for entity in entities(updates):
        if not isinstance(entity, dict) or entity.get("isDeleted", False) is not False:
            continue
        update = entity.get("tripUpdate")
        if not isinstance(update, dict):
            continue
        update_stamp = canonical_epoch(update.get("timestamp"))
        if not fresh(update_stamp, now):
            continue
        desc = _desc(update.get("trip"))
        if not desc or desc["tripId"] != leg["trip"] or desc["startDate"] != leg["day"]:
            continue
        rel = desc["scheduleRelationship"]
        if _relationship(rel, ("CANCELED", "CANCELLED", "DELETED", 3, 7)):
            if _descriptor_matches(desc, leg):
                cancellation_stamps.append(update_stamp)
            elif desc["routeId"] in (None, leg["route"]):
                uncertain_cancellation = True
            continue
        if not _descriptor_matches(desc, leg) or not _relationship(rel):
            continue
        scheduled = True
        key, _ = _vehicle_key(entity, update)
        if len(exact) != 1:
            continue
        position_key = exact[0][0]
        if key is not None and position_key != key:
            continue
        times = update.get("stopTimeUpdate")
        if not isinstance(times, list):
            times = []
        board = _endpoint_update(times, leg["board"], "departure", now)
        alight = _endpoint_update(times, leg["alight"], "arrival", now)
        matching.append((board, alight))
        matching_stamps.append(update_stamp)
    if cancellation_stamps:
        # Contradictory updates in one full snapshot cannot establish a
        # disruption, even if the cancellation was the last row received.
        if scheduled:
            return base | {"reason": "Conflicting updates for this dated trip. Service status is unknown."}
        base["minimum_evidence_timestamp"] = min(cancellation_stamps + (
            [base["minimum_evidence_timestamp"]] if "minimum_evidence_timestamp" in base else []))
        return base | {"status": "provider_cancellation_reported",
                       "reason": "Fresh provider update marks the dated indexed trip canceled or deleted; no prediction offered."}
    if uncertain_cancellation:
        return base | {"reason": "Possibly relevant cancellation could not be resolved; no prediction offered."}
    if len(exact) != 1 or not matching or len(set(matching)) != 1:
        return base | {"reason": base["reason"] + " Current dated trip identity and updates could not be matched unambiguously."}
    base["status"] = "provider_matched_trip"
    if "minimum_evidence_timestamp" in base:
        base["minimum_evidence_timestamp"] = min(matching_stamps + [base["minimum_evidence_timestamp"]])
    (board, board_status), (alight, alight_status) = matching[0]
    base.update(board_status=board_status, alight_status=alight_status)
    if "skipped" in {board_status, alight_status}:
        return base | {"status": "provider_stop_skipped_reported",
                       "reason": "Provider update marks a boarding or destination occurrence skipped; no prediction offered."}
    if ("conflicting_or_ambiguous_stop_update" in {board_status, alight_status}
            or (board is not None and alight is not None and alight < board)):
        return base | {"reason": "Conflicting, ambiguous or backward predictions; no prediction offered."}
    if board is not None:
        base["status"] = "board_prediction_available"
        base["board_prediction"] = board
    if alight is not None:
        base["alight_prediction"] = alight
    if board is not None and alight is not None:
        base["status"] = "leg_prediction_available"
    base["reason"] = ("Fresh provider-matched dated trip; endpoint predictions are community estimates, not verified service."
                      if board is not None or alight is not None else
                      "Dated trip was provider-matched, but no qualifying future endpoint prediction was present.")
    return base


def _metro_source(status, alerts, now, info):
    if not isinstance(status, dict) or not isinstance(alerts, dict):
        return False, []
    sources = status.get("sources")
    stamps = [integer(s.get("fetched_at")) for s in sources
              if isinstance(s, dict)] if isinstance(sources, list) else []
    checked = (isinstance(sources, list) and bool(sources)
               and all(isinstance(s, dict) and s.get("ok") is True
                       and fresh(s.get("fetched_at"), now, METRO_MAX_AGE) for s in sources))
    reported_count = integer(status.get("alerts"))
    if status.get("alerts") is not None and (reported_count is None or reported_count < 0):
        return False, [t for t in stamps if t is not None]
    rows = alerts.get("entity")
    count_agrees = (reported_count in (None, len(rows)) if isinstance(rows, list)
                    else reported_count == 0 and rows is None)
    return bool(checked and count_agrees and status.get("network") == "hyderabad" and status.get("ok") is True
                and info["status"] == "fresh"
                and integer(status.get("feed_time")) == info["timestamp"]), [t for t in stamps if t is not None]


def _selector(selector, leg):
    """True/False/None: match, definite nonmatch, or unresolved selector."""
    if not isinstance(selector, dict) or not selector:
        return None
    supported = {"agencyId", "routeId", "routeType", "directionId", "stopId", "trip"}
    if any(key not in supported and selector[key] is not None for key in selector):
        return None
    route, stop = selector.get("routeId"), selector.get("stopId")
    if any(value is not None and not _text(value) for value in
           (route, stop, selector.get("agencyId"))):
        return None
    if route is not None and route != leg["route"]:
        return False
    if stop is not None and stop not in leg["path"]:
        return False
    agency = selector.get("agencyId")
    if agency is not None and agency != "hmr":
        return None  # Unsupported agency alias is not evidence of exclusion.
    if selector.get("routeType") is not None:
        kind = integer(selector["routeType"])
        if kind is None:
            return None
        if kind != 1:
            return False
    if selector.get("directionId") is not None:
        if leg["direction"] is None or integer(selector["directionId"]) is None:
            return None
        if integer(selector["directionId"]) != leg["direction"]:
            return False
    if selector.get("trip") is not None:
        descriptor = _desc(selector["trip"])
        if not descriptor or not descriptor["tripId"]:
            return None
        if descriptor["tripId"] != leg["trip"]:
            return False
        if descriptor["routeId"] is not None and descriptor["routeId"] != leg["route"]:
            return False
        if descriptor["startDate"] is not None and descriptor["startDate"] != leg["day"]:
            return False
        if descriptor["directionId"] is not None:
            direction = integer(descriptor["directionId"])
            if direction is None or leg["direction"] is None:
                return None
            if direction != leg["direction"]:
                return False
        if descriptor["startTime"] is not None:
            start = _clock_secs(descriptor["startTime"])
            if start is None or leg["start_time"] is None:
                return None
            if start != leg["start_time"]:
                return False
    # A network/route-type-only selector is deliberately broad; it is not a
    # claimed closed station or a reason to cancel a timetable.
    return True if any(selector.get(key) is not None for key in supported) else None


def _overlap(alert, window, now):
    periods = alert.get("activePeriod", [])
    if not isinstance(periods, list):
        return None
    if not periods:   # GTFS: applies while published, future duration unknown.
        return True if window[0] <= now <= window[1] else None
    unresolved = False
    start_leg, end_leg = window
    for period in periods:
        if not isinstance(period, dict):
            unresolved = True
            continue
        start, end = integer(period.get("start")), integer(period.get("end"))
        if ((period.get("start") is not None and (start is None or start < 0))
                or (period.get("end") is not None and (end is None or end < 0))
                or (start is not None and end is not None and end <= start)):
            unresolved = True
            continue
        if (start is None or start <= end_leg) and (end is None or end > start_leg):
            return True
    return None if unresolved else False


def _metro_leg(leg, alerts, info, upstream, now):
    base = {"route_id": leg["route"], "status": "unknown_upstream_freshness",
            "matching_advisories": None, "unresolved_advisories": None,
            "effect_counts": {}, "reason": "Fresh upstream notices could not be verified."}
    if not upstream:
        return base
    if info["version_matches"] is False:
        return base | {"status": "source_version_mismatch",
                       "reason": "The published advisory feed reports a different schedule version."}
    count, unresolved = 0, 0
    effects = Counter()
    unique, conflicting = {}, set()
    for entity in entities(alerts):
        if not isinstance(entity, dict) or entity.get("isDeleted") is True:
            continue
        alert = entity.get("alert")
        if not isinstance(alert, dict):
            unresolved += 1
            continue
        key = _text(entity.get("id"))
        if not key:
            unresolved += 1
            continue
        if key in unique and unique[key] != alert:
            conflicting.add(key)
        unique[key] = alert
    unresolved += len(conflicting)
    for key, alert in unique.items():
        if key in conflicting:
            continue
        overlap = _overlap(alert, leg["window"], now)
        selectors = alert.get("informedEntity")
        matches = ([_selector(s, leg) for s in selectors]
                   if isinstance(selectors, list) and selectors else [None])
        if overlap is False or all(value is False for value in matches):
            continue
        if overlap is not True or True not in matches:
            unresolved += 1
            continue
        count += 1
        effect = alert.get("effect")
        effects[effect if isinstance(effect, str) and effect in _EFFECTS else "UNKNOWN_EFFECT"] += 1
    if count:
        status, reason = "relevant_advisory_observed", "A published selector and active time overlap this indexed leg."
    elif unresolved:
        status, reason = "unknown_advisory_scope", "Some advisories could not be resolved against this leg; lack of a match is not conclusive."
    else:
        status, reason = "no_relevant_advisory_observed", "No matching advisory was observed in this fresh snapshot; service is not independently verified."
    if info["version_matches"] is None:
        reason += " Advisory version was not supplied; matching used exact indexed selectors."
    return base | {"status": status, "matching_advisories": count,
                   "unresolved_advisories": unresolved, "effect_counts": dict(effects),
                   "reason": reason}


class LiveEvidence:
    """One instance per request/run; fetch each fixed endpoint at most once.

    The cached raw responses are private, transient memory. Only a sanitized
    derived result is returned; no source bodies, coordinates, vehicle/trip
    identifiers, or advisory text are exported from this module.
    """
    def __init__(self, fetcher=None, clock=None):
        self.fetcher = fetcher or get_json
        self.clock = clock or now_epoch
        self._cache = {}

    def _get(self, url):
        if url not in SOURCES:
            raise ValueError("Unsupported live evidence endpoint")
        if url not in self._cache:
            try:
                payload = self.fetcher(url)
                self._cache[url] = payload if isinstance(payload, dict) else None
            except Exception:  # Network/JSON failure is not proof of absence.
                self._cache[url] = None
        return self._cache[url]

    def check(self, mode, itinerary, conn, *, include_freshness=False):
        if mode not in {"bus", "metro"}:
            raise ValueError("mode must be bus or metro")
        now = integer(self.clock())
        if now is None or now <= 0:
            raise ValueError("Invalid evidence clock")
        sources = [POSITIONS, UPDATES] if mode == "bus" else [METRO_STATUS, METRO_ALERTS]
        result = {"status": "invalid_index_or_itinerary", "mode": mode, "checked_at": now,
                  "sources": sources, "source_details": {}, "static_feed_version": None,
                  "static_sha256": None, "legs": [],
                  "attribution": CREDIT if mode == "bus" else
                  "Hyderabad Metro operator notices via reclaim.city (community feed).",
                  "limitation": BUS_LIMITATION if mode == "bus" else METRO_LIMITATION}
        try:
            metadata = dict(conn.execute("SELECT key,value FROM metadata"))
            version = _version(metadata.get("feed_version"))
            digest = metadata.get("sha256")
            result["static_feed_version"] = version
            result["static_sha256"] = digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest) else None
            if metadata.get("mode") != mode or not isinstance(itinerary, dict):
                return result | {"reason": "Index mode does not match the requested itinerary."}
            provenance = itinerary.get("evidence")
            if isinstance(provenance, dict) and (
                    (provenance.get("feed_version") is not None and provenance["feed_version"] != metadata.get("feed_version"))
                    or (provenance.get("sha256") is not None and provenance["sha256"] != digest)):
                return result | {"reason": "Itinerary was calculated from a different schedule index."}
            legs = itinerary.get("legs")
            if not isinstance(legs, list) or not 1 <= len(legs) <= 2:
                return result | {"reason": "Expected one or two indexed itinerary legs."}
            indexed = [_indexed_leg(conn, leg) for leg in legs]
            if any(leg is None for leg in indexed):
                return result | {"reason": "One or more legs could not be matched to indexed trips, dates and stop sequences."}
        except (AttributeError, KeyError, TypeError, ValueError, sqlite3.Error):
            return result | {"reason": "Schedule index or itinerary could not be validated."}
        if mode == "bus":
            pos, updates = self._get(POSITIONS), self._get(UPDATES)
            # Re-evaluate the clock after network reads; a cached payload may age out.
            now = integer(self.clock()) or now
            result["checked_at"] = now
            # include_freshness controls output fields only, never which
            # provider input can change a travel decision.
            details = {"vehicle_positions": _header_info(pos, now, BUS_MAX_AGE, version, bus_snapshot=True),
                       "trip_updates": _header_info(updates, now, BUS_MAX_AGE, version, bus_snapshot=True)}
            positions = _positions(pos, now) if details["vehicle_positions"]["status"] == "fresh" else []
            annotations = [_bus_leg(leg, positions, updates or {}, now, details) for leg in indexed]
        else:
            status, alerts = self._get(METRO_STATUS), self._get(METRO_ALERTS)
            now = integer(self.clock()) or now
            result["checked_at"] = now
            info = _header_info(alerts, now, METRO_MAX_AGE, version)
            upstream, stamps = _metro_source(status, alerts, now, info)
            details = {"service_alerts": info, "upstream": {
                "status": "fresh" if upstream else "unknown_upstream_freshness",
                "timestamps": stamps, "ages_seconds": [now - t for t in stamps]}}
            annotations = [_metro_leg(leg, alerts or {}, info, upstream, now) for leg in indexed]
        states = {a["status"] for a in annotations}
        result["status"] = next(iter(states)) if len(states) == 1 else "partial_live_evidence"
        result["legs"] = [{"leg_index": i, **{k:v for k,v in annotation.items()
                          if include_freshness or k!="minimum_evidence_timestamp"}}
                          for i, annotation in enumerate(annotations)]
        result["source_details"] = details
        return result
