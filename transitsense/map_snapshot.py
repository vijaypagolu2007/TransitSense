"""Ephemeral, local-only display of source-reported Hyderabad bus observations.

This is not a tracking or ETA API. A position is never interpolated, correlated
across snapshots, assigned to a journey, or written to disk. The caller must
require an explicit user action and share the provider's 30-second fetch cache.
Only operator-provided fresh coordinates, age and exact indexed route
association are retained in the browser result; raw identities stay private.
"""
from collections import Counter, defaultdict
from datetime import date
import re
import sqlite3
import unicodedata

from .live import BUS_BASE, BUS_MAX_AGE, BBOX, CREDIT, fresh, header, inside, integer, number
from .evidence import POSITIONS
from .source_health import diagnose, canonical_epoch as _canonical_epoch

BUS_STATUS = BUS_BASE + "status.json"
SOURCES = (BUS_STATUS, POSITIONS)
# Keep a dense city view bounded even if the provider publishes a large feed.
MAX_MARKERS = 1500
MAX_ENTITIES = 100_000
MAX_STATUS_SKEW = 30
_VERSION = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
LIMITATION = (
    "Approximate Hyderabad-area bounds, not an official city boundary. "
    "Source-reported bus observations are unofficial and may be incomplete. "
    "Matching a static route is not verification of a particular journey, "
    "arrival, transfer or service availability; no live ETA is inferred. "
    "Coordinates are ephemeral and must not be archived or publicly redistributed "
    "without operator permission."
)


def _version(value):
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


def _identifier(value):
    # Never echo a malformed route or vehicle identifier.
    if (not isinstance(value, str) or not value or len(value) > 256 or
            any(unicodedata.category(ch).startswith("C") for ch in value)):
        return None
    return value


def _base(now):
    return {
        "status": "stale_or_unavailable",
        "checked_at": now,
        "feed_timestamp": None,
        "age_seconds": None,
        "feed_version": None,
        "static_version_match": None,
        "observed_count": None,
        "matched_route_count": None,
        "other_indexed_route_count": None,
        "unknown_route_count": None,
        "displayed_count": 0,
        "truncated": False,
        "observations": [],
        "route_catalog": {},
        "bounding_box": list(BBOX),
        "source": POSITIONS,
        "status_source": BUS_STATUS,
        "attribution": CREDIT,
        "limitation": LIMITATION,
        "reason": "Live source unavailable; current service is unknown.",
    }


def _expected_index_version(conn):
    if conn is None:
        return None
    try:
        rows = conn.execute(
            "SELECT key,value FROM metadata WHERE key IN ('mode','feed_version')").fetchall()
        if len(rows) != 2:
            return None
        meta = dict(rows)
        return _version(meta.get("feed_version")) if meta.get("mode") == "bus" else None
    except (sqlite3.Error, ValueError, TypeError):
        return None


def _indexed_routes(conn, version, *, require_unique=False):
    if conn is None:
        return None, set()
    try:
        rows = conn.execute(
            "SELECT key,value FROM metadata WHERE key IN ('mode','feed_version')").fetchall()
        if require_unique and len(rows) != 2:
            return None, set()
        meta = dict(rows)
        indexed_version = _version(meta.get("feed_version"))
        if meta.get("mode") != "bus" or not indexed_version or not version:
            return None, set()
        if indexed_version != version:
            return False, set()
        if require_unique:
            return True, {rid for rid, count in conn.execute(
                "SELECT route_id,count(*) FROM routes GROUP BY route_id")
                if count == 1 and _static_identifier(rid) is not None}
        return True, {row[0] for row in conn.execute("SELECT route_id FROM routes")
                      if _identifier(row[0]) is not None}
    except (sqlite3.Error, ValueError, TypeError):
        return None, set()


def _display_route_names(conn, displayed):
    """Resolve only version-matched, displayed route IDs to indexed public names."""
    if conn is None:
        return {}
    wanted = sorted({p["route_id"] for p in displayed if "route_id" in p})
    names = {}
    try:
        def clean(value, limit):
            if not isinstance(value, str) or len(value) > limit or any(unicodedata.category(ch).startswith("C") for ch in value):
                return ""
            return value.strip()
        for i in range(0, len(wanted), 250):
            batch = wanted[i:i+250]
            sql = "SELECT route_id,short_name,long_name FROM routes WHERE route_id IN (" + ",".join("?" for _ in batch) + ")"
            for rid, number, name in conn.execute(sql, batch):
                number, name = clean(number, 100), clean(name, 500)
                if number or name:
                    names[rid] = {"route_number":number,"route_name":name}
    except (sqlite3.Error, ValueError, TypeError):
        return {}
    return names


def _point_observations(rows, now):
    """Historical V5 baseline for the frozen identity audit; not used by snapshot()."""
    records = []
    aliases = defaultdict(set)
    for entity in rows:
        if not isinstance(entity, dict) or entity.get("isDeleted") is True:
            continue
        vehicle = entity.get("vehicle")
        if not isinstance(vehicle, dict):
            continue
        stamp = integer(vehicle.get("timestamp"))
        if not fresh(stamp, now, BUS_MAX_AGE):
            continue
        point = vehicle.get("position")
        if not isinstance(point, dict) or not inside(point):
            continue
        descriptor = vehicle.get("vehicle")
        explicit = _identifier(descriptor.get("id")) if isinstance(descriptor, dict) else None
        entity_key = _identifier(entity.get("id"))
        if explicit is None and entity_key is None:
            continue
        if explicit is not None and entity_key is not None:
            aliases[entity_key].add(explicit)
        trip = vehicle.get("trip")
        route = _identifier(trip.get("routeId")) if isinstance(trip, dict) else None
        # A cancelled/unscheduled/otherwise unrecognized descriptor cannot
        # establish a route association. The physical observation can remain.
        relationship = trip.get("scheduleRelationship") if isinstance(trip, dict) else None
        if isinstance(relationship, bool) or relationship not in (None, "SCHEDULED", 0):
            route = None
        observation = (number(point["latitude"]), number(point["longitude"]), stamp, route)
        records.append((explicit, entity_key, observation))

    # A duplicate may omit its embedded vehicle ID while keeping the same
    # entity ID. Resolve that alias inside this snapshot only; contradictory
    # aliases and conflicting locations/route assignments are excluded.
    accepted, conflict = {}, set()
    for entity_key, keys in aliases.items():
        if len(keys) > 1:
            conflict.update(keys)
            conflict.add(entity_key)
    for explicit, entity_key, observation in records:
        keys = aliases.get(entity_key, set())
        key = explicit or (next(iter(keys)) if len(keys) == 1 else entity_key)
        if key in accepted and accepted[key] != observation:
            conflict.add(key)
        accepted[key] = observation
    # No identity or raw records leave this helper.
    return [point for key, point in accepted.items() if key not in conflict]



# Fixed categories; no raw trip, vehicle or provider entity identifiers appear
# in the response. "indexed_trip_route" is a static route association ONLY,
# never proof of a particular dated vehicle trip or current service.
_IDENTITY_BASES = ("reported_route", "indexed_trip_route", "unknown")
_UNKNOWN_REASONS = (
    "index_scope_unavailable", "malformed_descriptor", "non_scheduled_relationship",
    "missing_route_and_trip", "trip_lookup_unavailable", "indexed_trip_invalid_or_ambiguous",
    "route_trip_conflict", "direction_trip_conflict", "trip_not_indexed", "route_not_indexed",
)
_DIAGNOSTIC_SCOPE = (
    "First blocking reason for each qualifying unknown-route observation, after freshness, "
    "area and within-snapshot deduplication. This is not fleet coverage, route failure, "
    "operator-confirmed trip identity or current service. Missing index/version prevents "
    "descriptor attribution and takes priority over other reasons."
)
_START_DATE = re.compile(r"[0-9]{8}")
# GTFS service times may extend beyond midnight. Validate syntax only;
# do not compare to ordinary clock time or infer that a trip operates.
_START_TIME = re.compile(r"[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]")
_INVALID = object()


def _static_identifier(value):
    candidate = _identifier(value)
    return candidate if candidate is not None and candidate == candidate.strip() else None


def _optional_identifier(value):
    return None if value is None else (_static_identifier(value) or _INVALID)


def _optional_start_date(value):
    if value is None:
        return None
    if not isinstance(value, str) or not _START_DATE.fullmatch(value):
        return _INVALID
    try:
        date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    except ValueError:
        return _INVALID
    return value


def _optional_start_time(value):
    if value is None:
        return None
    return value if isinstance(value, str) and _START_TIME.fullmatch(value) else _INVALID


def _descriptor_signature(trip):
    """Typed, bounded identity fields retained only inside one invocation.

    Conflicting route, trip or dated-service descriptors on duplicates make the
    observation ambiguous even when coordinate and route claims agree.
    """
    if trip is None:
        return (None, None, True, None, None, None)
    if not isinstance(trip, dict):
        return (_INVALID, _INVALID, False, _INVALID, _INVALID, _INVALID)
    relationship = trip.get("scheduleRelationship")
    scheduled = (relationship is None or
                 type(relationship) is int and relationship == 0 or
                 isinstance(relationship, str) and relationship == "SCHEDULED")
    # Populated optional dates/times must be syntactically valid; they also
    # participate in duplicate contradiction checks. A valid date or time is
    # never evidence of a dated trip or service occurrence.
    direction = trip.get("directionId")
    if direction is not None and (type(direction) is not int or direction not in (0, 1)):
        direction = _INVALID
    return (_optional_identifier(trip.get("routeId")),
            _optional_identifier(trip.get("tripId")), scheduled,
            _optional_start_date(trip.get("startDate")),
            _optional_start_time(trip.get("startTime")), direction)


def _indexed_trip_routes(conn, trip_ids, known_routes):
    """Map exact trip ID strings to unique indexed routes, version gated.

    Absence differs from an invalid/ambiguous static row (None). A query
    failure fails closed for any descriptor claiming a trip ID. Only current
    observation IDs are queried, in bounded parameterized batches.
    """
    result = {}
    if not trip_ids:
        return result
    if conn is None:
        return None
    try:
        ids = sorted(trip_ids)
        for i in range(0, len(ids), 250):
            batch = ids[i:i + 250]
            wanted = set(batch)
            sql = "SELECT trip_id,route_id,direction_id FROM trips WHERE trip_id IN (" + ",".join("?" for _ in batch) + ")"
            for tid, rid, direction in conn.execute(sql, batch):
                if tid not in wanted:
                    continue
                # A malformed row, or any duplicated trip (even agreeing rows)
                # is not a unique mapping. Never promote such evidence.
                if (tid in result or _static_identifier(rid) is None or rid not in known_routes
                        or direction is not None and (type(direction) is not int or direction not in (0, 1))):
                    result[tid] = None
                else:
                    result[tid] = (rid, direction)
    except (sqlite3.Error, ValueError, TypeError):
        return None
    return result


def _route_identity(signature, known_routes, lookup, *, scope_available):
    """Conservative static-route association; one aggregate blocker if unknown."""
    route, trip, scheduled, start_date, start_time, direction = signature
    def blocked(reason):
        return None, "unknown", reason
    if not scope_available:
        return blocked("index_scope_unavailable")
    if any(value is _INVALID for value in (route, trip, start_date, start_time, direction)):
        return blocked("malformed_descriptor")
    if not scheduled:
        return blocked("non_scheduled_relationship")
    if route is None and trip is None:
        return blocked("missing_route_and_trip")
    if trip is not None:
        if lookup is None:
            return blocked("trip_lookup_unavailable")
        if trip in lookup:
            mapped = lookup[trip]
            if mapped is None:
                return blocked("indexed_trip_invalid_or_ambiguous")
            mapped_route, mapped_direction = mapped
            if route is not None and route != mapped_route:
                return blocked("route_trip_conflict")
            if (direction is not None and mapped_direction is not None and
                    direction != mapped_direction):
                return blocked("direction_trip_conflict")
            if route is None:
                return mapped_route, "indexed_trip_route", None
    if route in known_routes:
        # A publisher-reported known route is still route-only when the trip
        # is absent from the bounded local index; no dated identity is inferred.
        return route, "reported_route", None
    return blocked("trip_not_indexed" if route is None else "route_not_indexed")


def _validated_point_observations(rows, now, known_routes, conn, *, scope_available):
    """V6 route association, preserving only private within-snapshot dedup.

    Different namespaces prevent an unrelated entity ID from masquerading as
    a vehicle ID. A shared entity alias cannot point to multiple vehicles.
    Complete descriptor signatures, not just routes, participate in dedup.
    """
    records, aliases = [], defaultdict(set)
    for entity in rows:
        if not isinstance(entity, dict) or entity.get("isDeleted", False) is not False:
            continue
        v = entity.get("vehicle")
        if not isinstance(v, dict):
            continue
        stamp = _canonical_epoch(v.get("timestamp"))
        point = v.get("position")
        if not fresh(stamp, now, BUS_MAX_AGE) or not isinstance(point, dict) or not inside(point):
            continue
        d = v.get("vehicle")
        explicit = _identifier(d.get("id")) if isinstance(d, dict) else None
        eid = _identifier(entity.get("id"))
        if explicit is None and eid is None:
            continue
        if explicit is not None and eid is not None:
            aliases[eid].add(explicit)
        observation = (number(point["latitude"]), number(point["longitude"]),
                       stamp, _descriptor_signature(v.get("trip")))
        records.append((explicit, eid, observation))

    accepted, conflict = {}, set()
    for eid, keys in aliases.items():
        if len(keys) > 1:
            conflict.update(("vehicle", key) for key in keys)
            conflict.add(("entity", eid))
    for explicit, eid, observation in records:
        keys = aliases.get(eid, set())
        key = (("vehicle", explicit) if explicit is not None else
               ("vehicle", next(iter(keys))) if len(keys) == 1 else ("entity", eid))
        if key in accepted and accepted[key] != observation:
            conflict.add(key)
        accepted[key] = observation

    points = [row for key, row in accepted.items() if key not in conflict]
    trip_ids = {signature[1] for _, _, _, signature in points
                if signature[2] and signature[0] is not _INVALID
                and isinstance(signature[1], str)}
    lookup = _indexed_trip_routes(conn, trip_ids, known_routes)
    return [(lat, lon, stamp, *_route_identity(signature, known_routes, lookup,
                                               scope_available=scope_available))
            for lat, lon, stamp, signature in points]


def snapshot(fetcher, now: int, index_conn_or_None, route_ids: list[str], *, clock=None) -> dict:
    """Fetch status and positions once via a caller-managed short-term cache.

    `matched_route_count` counts fresh observations associated with the exact
    supplied indexed route IDs only; `other_indexed_route_count` covers other
    known indexed IDs. Counts reflect all qualifying observations before any
    display cap, with the selected routes prioritized in the capped result.
    If supplied, clock() returns the completion-time UTC epoch to avoid
    overstating freshness after a slow network response.
    """
    out = _base(now)
    if type(now) is not int or _canonical_epoch(now) is None:
        return out | {"reason": "Clock unavailable; current service is unknown."}
    expected_version = _expected_index_version(index_conn_or_None)
    status, positions = None, None
    positions_requested = False
    out["source_health"] = diagnose(status, now=now, expected_version=expected_version)
    try:
        status = fetcher(BUS_STATUS)
        out["source_health"] = diagnose(status, now=now, expected_version=expected_version)
        if out["source_health"]["provider"]["state"] != "accepted":
            return out | {"reason": "Provider status is unavailable, stale, or unhealthy; current service is unknown."}
        positions_requested = True
        positions = fetcher(POSITIONS)
        if clock is not None:
            completed_at = clock()
            if type(completed_at) is not int or _canonical_epoch(completed_at) is None:
                return out | {"reason": "Clock unavailable; current service is unknown."}
            now = completed_at
            out["checked_at"] = now
        out["source_health"] = diagnose(status, positions, now=now,
                                        expected_version=expected_version)
        if not isinstance(positions, dict):
            return out
        stamp, raw_version = header(positions)
        version = _version(raw_version)
        matches, known = _indexed_routes(index_conn_or_None, version, require_unique=True)
        out.update(feed_timestamp=stamp, age_seconds=now - stamp,
                   feed_version=version, static_version_match=matches)
        # Apply the shared strict timestamp/provider diagnostic gates. Retain
        # physical observations for a version unknown/mismatch as before,
        # but never associate those observations with an indexed route.
        feed_state = out["source_health"]["positions"]["state"]
        if feed_state not in ("accepted", "version_mismatch", "version_unknown"):
            return out | {"reason": "Positions and provider status are stale, future-dated, malformed, or out of sync; current service is unknown."}
        if feed_state != "accepted":
            matches = False if feed_state == "version_mismatch" else None
            known = set()
            out["static_version_match"] = matches
        rows = positions.get("entity")
        if not isinstance(rows, list) or len(rows) > MAX_ENTITIES:
            return out | {"reason": "Position snapshot is missing, malformed, or too large; current service is unknown."}
        observations = []
        counts = Counter()
        basis_counts = dict.fromkeys(_IDENTITY_BASES, 0)
        unknown_reasons = dict.fromkeys(_UNKNOWN_REASONS, 0)
        selected = set(route_ids) & known
        for lat, lon, timestamp, route, basis, blocker in _validated_point_observations(
                rows, now, known, index_conn_or_None if matches is True else None,
                scope_available=matches is True):
            basis_counts[basis] += 1
            if blocker is not None:
                unknown_reasons[blocker] += 1
            association = ("selected_route" if route in selected else
                           "other_indexed_route" if route in known else "route_unknown")
            counts[association] += 1
            point = {"lat": lat, "lon": lon, "age_seconds": now - timestamp,
                     "association": association}
            if association != "route_unknown":
                point["route_id"] = route
            observations.append(point)
        # Prioritize exact selected route observations. Sort by age then
        # coordinates, never by an identifier or provider order that could
        # disclose a stable tracking key.
        priority = {"selected_route": 0, "other_indexed_route": 1, "route_unknown": 2}
        observations.sort(key=lambda p: (priority[p["association"]], p["age_seconds"],
                                         p["lat"], p["lon"], p.get("route_id", "")))
        total = len(observations)
        limited = total > MAX_MARKERS
        displayed = observations[:MAX_MARKERS]
        return out | {
            "status": "fresh_observations",
            "observed_count": total,
            "matched_route_count": counts["selected_route"],
            "other_indexed_route_count": counts["other_indexed_route"],
            "unknown_route_count": counts["route_unknown"],
            "route_identity_counts": basis_counts,
            "route_identity_diagnostics": {
                "unknown_reason_counts": unknown_reasons,
                "scope_note": _DIAGNOSTIC_SCOPE,
            },
            "displayed_count": len(displayed),
            "truncated": limited,
            "observations": displayed,
            "route_catalog": _display_route_names(index_conn_or_None, displayed) if matches is True else {},
            "reason": (
                ("No qualifying fresh bus observations in the approximate area; "
                 "service remains unknown." if not total else
                 "Fresh source-reported bus observations; actual service and arrival remain unverified.")
                + (" Route association unavailable because the indexed static feed version is missing or mismatched."
                   if matches is not True else "")
                + (f" Display limited to {MAX_MARKERS} observations, selected routes prioritized."
                   if limited else "")
            ),
        }
    except Exception:
        # Provider/parse errors must never leak raw data, keys, or traceback.
        if positions_requested:
            out["source_health"] = diagnose(status, positions, now=now,
                                            expected_version=expected_version)
        return out | {"reason": "Bus position source or snapshot parsing unavailable; current service is unknown."}


def unsupported(now: int) -> dict:
    """Metro has no verified live vehicle feed; no provider is contacted."""
    return _base(now) | {
        "status": "not_supported",
        "source": None,
        "status_source": None,
        "attribution": None,
        "reason": "Hyderabad Metro has no verified live train positions; timetable/advisories only.",
        "limitation": "No live metro train ETA or position is available.",
    }
