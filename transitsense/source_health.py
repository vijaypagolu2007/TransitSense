"""Pure, aggregate-only diagnostic for community RTC realtime snapshots.

The publisher's header describes a generation, not every entity. A healthy
snapshot is therefore not a statement that a bus is running, on time, safe,
or that any publisher's trip/route matching is operator-confirmed.

The caller owns fetching, caching, and completion-time clock selection. This
module does not request data, retain payloads, infer identities, or expose
coordinates, payload strings, or raw identifiers.
"""
from __future__ import annotations

import re

from .live import BUS_MAX_AGE

# Keep synchronized with the existing map snapshot acceptance policy; the
# module intentionally does not import map_snapshot (which can import us).
MAX_STATUS_SKEW = 30
FUTURE_TOLERANCE = 30
MAX_ENTITIES = 100_000
_MAX_EPOCH = 253_402_300_799  # 9999-12-31 UTC; bound malformed values.
# These names, not arbitrary publisher keys, are the only optional aggregate
# counters allowed to leave the diagnostic. They are statewide and unverified.
_QUALITY_FIELDS = (
    "consecutive_failures", "vehicles", "on_route", "on_trip", "on_new_trip",
    "trip_updates", "stop_time_updates", "input_buses", "stale_vehicle_dropped",
    "bad_position", "bad_timestamp", "future_fix_dropped", "duplicate_vehicle_id_dropped",
    "stale_no_trip", "trip_not_running_now", "trip_wrong_direction", "trip_far_from_line",
    "trip_lost_to_another_bus", "on_trip_off_its_line", "trip_second_choice",
    "stop_times_repaired", "updates_with_times_repaired", "stop_repeats_dropped",
    "updates_cut_at_broken_time", "guard_duplicate_trip_dropped", "guard_backward_dropped",
    "future_fix_clamped", "new_trips",
)
_AGE_FIELDS = ("input_age_s", "newest_fix_age_s")
_VERSION = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_NOT_REQUESTED = object()
_SCOPE = (
    "Publisher-wide payload timestamp counts before geometry, identity, or deduplication checks; "
    "not fleet coverage, operator-confirmed matches, live arrival accuracy, or a "
    "service availability statement. Missing, stale, or zero observations leave service unknown."
)


def _uint(value, ceiling):
    """Accept canonical integral JSON values and protobuf int64 strings only."""
    if type(value) is int:
        n = value
    elif isinstance(value, str) and len(value) <= 12 and value.isascii() and value.isdecimal():
        # GTFS-RT JSON may encode uint64 timestamps as decimal strings.
        n = int(value)
    else:
        return None
    return n if 0 <= n <= ceiling else None


def canonical_epoch(value):
    """Parse a bounded positive epoch; malformed or boolean values return None."""
    n = _uint(value, _MAX_EPOCH)
    return n if n else None


def _age_state(age):
    if age is None:
        return "malformed"
    if age < -FUTURE_TOLERANCE:
        return "future_dated"
    if age > BUS_MAX_AGE:
        return "stale"
    return "accepted"


def _version(value):
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else None


def _provider(status, now, expected_version):
    result = {
        "state": "unavailable", "feed_age_seconds": None,
        "generated_age_seconds": None, "last_ok_age_seconds": None,
        "input_time_age_seconds": None, "newest_fix_age_seconds": None,
        "static_version_match": None, "feed_written": None,
        "quality_counters": {}, "reported_ages_seconds": {},
        "optional_fields_rejected": 0,
    }
    if status is None:
        return result, None, None
    if not isinstance(status, dict):
        result["state"] = "malformed"
        return result, None, None
    stamp = canonical_epoch(status.get("feed_time"))
    result["feed_age_seconds"] = now - stamp if stamp is not None else None
    for field in ("generated", "last_ok", "input_time", "newest_fix"):
        if field not in status:
            continue
        candidate = canonical_epoch(status[field])
        if candidate is None:
            result["optional_fields_rejected"] += 1
            continue
        result[field + "_age_seconds"] = now - candidate
    for field in _QUALITY_FIELDS:
        if field not in status:
            continue
        value = _uint(status[field], 1_000_000_000)
        if value is None:
            result["optional_fields_rejected"] += 1
        else:
            result["quality_counters"][field] = value
    for field in _AGE_FIELDS:
        if field not in status:
            continue
        value = _uint(status[field], _MAX_EPOCH)
        if value is None:
            result["optional_fields_rejected"] += 1
        else:
            result["reported_ages_seconds"][field] = value
    reported_version = _version(status.get("static_feed_version"))
    if "static_feed_version" in status and reported_version is None:
        result["optional_fields_rejected"] += 1
    expected = _version(expected_version)
    if reported_version is not None and expected is not None:
        result["static_version_match"] = reported_version == expected
    if "feed_written" in status:
        if type(status["feed_written"]) is bool:
            result["feed_written"] = status["feed_written"]
        else:
            result["optional_fields_rejected"] += 1
    if type(status.get("ok")) is not bool:
        result["state"] = "malformed"
    elif status["ok"] is False:
        result["state"] = "unhealthy"
    else:
        result["state"] = _age_state(result["feed_age_seconds"])
        # If supplied, stale/future status-generation time is independent
        # evidence that this is not a currently generated report. Badly typed
        # optional values remain explicitly rejected rather than promoted.
        generated_age = result["generated_age_seconds"]
        if result["state"] == "accepted" and generated_age is not None:
            result["state"] = _age_state(generated_age)
    return result, stamp, reported_version


def _entity_counts(rows, payload_key, now):
    counts = dict.fromkeys(("total", "invalid_or_deleted", "fresh", "stale",
                            "future_dated", "missing_or_invalid_timestamp"), 0)
    counts["total"] = len(rows)
    for entity in rows:
        if (not isinstance(entity, dict) or entity.get("isDeleted", False) is not False
                or not isinstance(entity.get(payload_key), dict)):
            counts["invalid_or_deleted"] += 1
            continue
        stamp = canonical_epoch(entity[payload_key].get("timestamp"))
        state = _age_state(now - stamp if stamp is not None else None)
        counts[{"accepted": "fresh", "malformed": "missing_or_invalid_timestamp"}.get(state, state)] += 1
    return counts


def _feed(feed, payload_key, *, now, provider_state, provider_stamp, provider_version, expected_version):
    result = {
        "state": "not_requested", "header_age_seconds": None,
        "version_match": None, "entity_counts": None,
    }
    if feed is _NOT_REQUESTED:
        return result
    if feed is None:
        return result | {"state": "unavailable"}
    if not isinstance(feed, dict) or not isinstance(feed.get("header"), dict):
        return result | {"state": "malformed"}
    h = feed["header"]
    # Match the app's full-dataset-only acceptance, never treat an incremental
    # snapshot as a complete row population.
    if h.get("incrementality", "FULL_DATASET") != "FULL_DATASET":
        return result | {"state": "malformed"}
    stamp = canonical_epoch(h.get("timestamp"))
    if stamp is None:
        return result | {"state": "malformed"}
    result["header_age_seconds"] = now - stamp
    version = _version(h.get("feedVersion"))
    expected = _version(expected_version)
    if version is not None and expected is not None:
        result["version_match"] = version == expected
    if provider_state != "accepted" or provider_stamp is None:
        return result | {"state": "provider_rejected"}
    state = _age_state(result["header_age_seconds"])
    if state != "accepted":
        return result | {"state": state}
    if abs(stamp - provider_stamp) > MAX_STATUS_SKEW:
        return result | {"state": "out_of_sync"}
    if version is not None and provider_version is not None and version != provider_version:
        # Three-way coherence: the status report and feed can belong to
        # different static generations even if the header matches our index.
        return result | {"state": "version_mismatch"}
    if result["version_match"] is None:
        return result | {"state": "version_unknown"}
    if result["version_match"] is False:
        return result | {"state": "version_mismatch"}
    rows = feed.get("entity")
    if not isinstance(rows, list) or len(rows) > MAX_ENTITIES:
        return result | {"state": "malformed"}
    return result | {
        "state": "accepted", "entity_counts": _entity_counts(rows, payload_key, now),
    }


def diagnose(status, positions=_NOT_REQUESTED, updates=_NOT_REQUESTED, *, now: int,
             expected_version: str | None = None) -> dict:
    """Report safe source diagnostics, with independent per-endpoint gates.

    ``None`` is a requested but unavailable endpoint; omitting an endpoint is
    not requested. A matching static version is required before counting
    accepted entities. Health is deliberately diagnostic-only: neither
    ``healthy`` nor ``degraded`` establishes service or a particular journey.
    Invalid trusted clock input is rejected rather than silently using wall
    time (which could make repeated evaluations disagree).
    """
    if type(now) is not int or canonical_epoch(now) is None:
        raise ValueError("Expected a valid completion-time UTC epoch")
    provider, stamp, version = _provider(status, now, expected_version)
    feed_args = dict(now=now, provider_state=provider["state"],
                     provider_stamp=stamp, provider_version=version, expected_version=expected_version)
    p = _feed(positions, "vehicle", **feed_args)
    u = _feed(updates, "tripUpdate", **feed_args)
    requested = [f for f in (p, u) if f["state"] != "not_requested"]
    accepted = [f for f in requested if f["state"] == "accepted"]
    if provider["state"] != "accepted" or (requested and not accepted):
        health = "unavailable"
    elif (not requested or len(accepted) != len(requested)
          or provider["optional_fields_rejected"]
          or any(f["entity_counts"]["fresh"] == 0 for f in accepted)):
        health = "degraded"
    else:
        health = "healthy"
    return {
        "status": health, "checked_at": now, "provider": provider,
        "positions": p, "trip_updates": u, "scope_note": _SCOPE,
    }
