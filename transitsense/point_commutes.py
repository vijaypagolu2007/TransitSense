"""Explicit local memory for named Hyderabad point-to-point commutes.

Only deliberate Save, Remember and Forget actions write. Read APIs never create
or migrate a database. History retains bounded, allowlisted derived evidence,
not raw positions, journeys, provider text, model output, or historical ETAs.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from uuid import uuid4

from .map_geometry import inside_bbox
from .walking import distance_m as walking_distance_m
from .places import POINT_CLASSES, AREA_CLASSES

MAX_HISTORY = 20
DECISION_STATES = frozenset({
    "no_supported_journey", "partial_search_no_option", "schedule_only",
    "deadline_estimated_missed", "live_evidence_unknown", "route_observed",
    "provider_trip_evidence", "metro_advisory_observed", "alternative_recommended",
    "confirmed_disruption_no_feasible_alternative", "alternative_due_to_advisory",
    "metro_no_service_advisory_no_feasible_alternative",
})
RECOMMENDATIONS = frozenset({"bus", "metro", "mixed", "none"})
MODES = frozenset({"bus", "metro"})
DEADLINE_STATES = frozenset({"not_requested", "unknown", "within_schedule_only", "after_schedule_only"})
EVIDENCE_STATES = frozenset({
    "not_checked", "invalid_or_mismatched", "stale_or_future", "unknown",
    "unknown_source", "malformed_source", "source_version_mismatch",
    "invalid_index_or_itinerary", "no_matched_route_observed", "no_relevant_advisory_observed",
    "unknown_upstream_freshness", "unknown_advisory_scope", "route_observed",
    "provider_matched_trip", "board_prediction_available", "leg_prediction_available",
    "provider_stop_skipped_reported", "provider_cancellation_reported", "relevant_advisory_observed",
    "metro_no_service_advisory",
})
COUNT_FIELDS = frozenset({
    "matched_buses", "matching_advisories", "confirmed_disruption_legs", "checked_legs",
    "unknown_legs", "candidate_count", "disrupted_candidates", "deadline_fitting_candidates",
    "advisory_no_service_candidates",
})
STAMP_FIELDS = frozenset({"vehicle_positions", "trip_updates", "service_alerts", "oldest_upstream"})
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
_REVISION = re.compile(r"[0-9a-f]{32}")
_TIMES = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS point_commutes (
         name TEXT PRIMARY KEY,
         mode TEXT NOT NULL CHECK(mode='multimodal'),
         origin_lat REAL NOT NULL, origin_lon REAL NOT NULL, origin_name TEXT,
         destination_lat REAL NOT NULL, destination_lon REAL NOT NULL, destination_name TEXT,
         depart_time TEXT, arrive_by TEXT,
         revision TEXT NOT NULL,
         network TEXT CHECK(network IS NULL OR network='bus_only'),
         bus_transfers INTEGER CHECK(bus_transfers IS NULL OR bus_transfers IN (0,1)),
         access_points TEXT,
         CHECK(origin_lat != destination_lat OR origin_lon != destination_lon)
       )""",
    """CREATE TABLE IF NOT EXISTS point_commute_history (
         name TEXT NOT NULL REFERENCES point_commutes(name) ON DELETE CASCADE,
         checked_at INTEGER NOT NULL,
         summary TEXT NOT NULL,
         recommendation_signature TEXT NOT NULL,
         PRIMARY KEY(name,checked_at)
       )""",
)


def _text(value, max_len, *, optional=False):
    if optional and value is None:
        return None
    if not isinstance(value, str) or len(value) > max_len or not value.strip():
        raise ValueError("Invalid commute or place name.")
    if any(unicodedata.category(c).startswith("C") for c in value) or any(c in "<>" for c in value):
        raise ValueError("Commute or place names may not contain markup or control characters.")
    return value.strip()


def _name(value):
    return _text(value, 100)


def _local_time(value):
    if value is not None and (not isinstance(value, str) or not _TIMES.fullmatch(value)):
        raise ValueError("Commute times must be HH:MM in local India time.")
    return value


def _point(value):
    if not isinstance(value, dict):
        raise ValueError("Select a point within the Hyderabad pilot area.")
    lat, lon = value.get("lat"), value.get("lon")
    try:
        valid = inside_bbox(lat, lon)
    except (OverflowError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("Select a point within the Hyderabad pilot area.")
    label = value.get("name")
    # A missing/empty display label is fine; no other metadata is persisted.
    if label == "":
        label = None
    return (float(lat), float(lon), _text(label, 160, optional=True))


def _scope(network, bus_transfers, access_points, origin, destination):
    """Canonical explicit saved scope; no opaque provider proof or path persists."""
    if type(bus_transfers) is not int or bus_transfers not in (0, 1):
        raise ValueError("Bus transfer preference must be 0 or 1.")
    if network is None:
        if bus_transfers != 0 or access_points is not None:
            raise ValueError("Mapped access or bus transfer preferences require explicit Bus + Walk scope.")
        return None, None, None
    if network != "bus_only" or not isinstance(network, str):
        raise ValueError("Invalid saved point network preference.")
    if access_points is None:
        access_points = {}
    if not isinstance(access_points, dict) or not set(access_points) <= {"origin", "destination"}:
        raise ValueError("Invalid mapped access preferences.")
    points = {"origin":origin, "destination":destination}
    clean = {}
    area_kinds = frozenset().union(*AREA_CLASSES.values())
    for side, entry in access_points.items():
        if not isinstance(entry, dict) or set(entry) != {"landmark","gap_m"}:
            raise ValueError("Mapped access must retain only the original landmark and gap.")
        landmark, gap = entry["landmark"], entry["gap_m"]
        if not isinstance(landmark, dict) or set(landmark) != {"name","kind","lat","lon","coordinate_basis"}:
            raise ValueError("Invalid original public landmark.")
        name=_text(landmark["name"],160)
        kind=_text(landmark["kind"],60)
        basis=landmark["coordinate_basis"]
        classes=POINT_CLASSES if basis == "source_point" else area_kinds if basis == "representative_point" else ()
        try:
            valid = inside_bbox(landmark["lat"],landmark["lon"])
        except (OverflowError,TypeError,ValueError):
            valid = False
        if kind not in classes or not valid:
            raise ValueError("Invalid original public landmark kind or coordinate.")
        lat,lon=float(landmark["lat"]),float(landmark["lon"])
        actual=walking_distance_m((lat,lon), points[side][:2])
        if type(gap) is not int or not 1 <= gap <= 800 or not 1 <= actual <= 800 or round(actual) != gap:
            raise ValueError("Mapped access gap must match the rounded straight-line distance within 1–800 m.")
        clean[side]={"landmark":{"name":name,"kind":kind,"lat":lat,"lon":lon,"coordinate_basis":basis},"gap_m":gap}
    return network, bus_transfers, json.dumps(clean,sort_keys=True,separators=(",",":"),ensure_ascii=True)


def _scope_on_row(row, origin, destination):
    keys=set(row.keys())
    if "network" not in keys:
        return None,None,None
    network=row["network"]
    transfers=row["bus_transfers"] if "bus_transfers" in keys else None
    access=row["access_points"] if "access_points" in keys else None
    if network is None:
        if transfers is not None or access is not None:
            raise ValueError("Invalid saved legacy point scope.")
        return None,None,None
    if not isinstance(access,str) or len(access)>8192:
        raise ValueError("Invalid saved point access metadata.")
    decoded=json.loads(access)
    if not isinstance(decoded,dict):
        raise ValueError("Invalid saved point access metadata.")
    return _scope(network,transfers,decoded,origin,destination)


def _path(db):
    if str(db) == ":memory:":
        raise ValueError("Named point commute memory requires a persistent database.")
    return Path(db).expanduser()


@contextmanager
def _read(db):
    path = _path(db)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        yield conn


@contextmanager
def _write(db, *, create=False):
    path = _path(db)
    if create:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        connection = sqlite3.connect(path, timeout=10)
    elif path.is_file():
        # mode=rw prevents a vanished file being recreated by a stale action.
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=10)
    else:
        yield None
        return
    with closing(connection) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA secure_delete=ON")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if create:
                for statement in _SCHEMA:
                    conn.execute(statement)
                # Migration is an explicit Save transaction only. Legacy
                # records retain NULL scope and existing revision/history.
                columns={row[1] for row in conn.execute("PRAGMA table_info(point_commutes)")}
                for key, definition in (("network","TEXT CHECK(network IS NULL OR network='bus_only')"),
                                        ("bus_transfers","INTEGER CHECK(bus_transfers IS NULL OR bus_transfers IN (0,1))"),
                                        ("access_points","TEXT")):
                    if key not in columns:
                        conn.execute(f"ALTER TABLE point_commutes ADD COLUMN {key} {definition}")
            yield conn


def _has_table(conn, table):
    return conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _select(conn, name):
    if not _has_table(conn, "point_commutes"):
        return None
    return conn.execute("SELECT * FROM point_commutes WHERE name=?", (name,)).fetchone()


def _profile(row):
    if row is None:
        return None

    def point(prefix):
        value = {"lat": row[prefix + "_lat"], "lon": row[prefix + "_lon"]}
        if row[prefix + "_name"] is not None:
            value["name"] = row[prefix + "_name"]
        return value

    result={"name": row["name"], "mode": "multimodal",
            "origin": point("origin"), "destination": point("destination"),
            "depart_time": row["depart_time"], "arrive_by": row["arrive_by"],
            "revision": row["revision"]}
    network,transfers,access=_scope_on_row(row,_point(result["origin"]),_point(result["destination"]))
    if network is not None:
        result.update(network=network,bus_transfers=transfers,access_points=json.loads(access))
    return result


def save_point_commute(db, name, origin, destination, depart_time=None, arrive_by=None, *, network=None, bus_transfers=0, access_points=None):
    """Save or deliberately replace named point preferences; identical saves are stable."""
    name, origin, destination = _name(name), _point(origin), _point(destination)
    depart_time, arrive_by = _local_time(depart_time), _local_time(arrive_by)
    if origin[:2] == destination[:2]:
        raise ValueError("Commute must have distinct origin and destination points.")
    scope=_scope(network,bus_transfers,access_points,origin,destination)
    fields = ("origin_lat", "origin_lon", "origin_name", "destination_lat",
              "destination_lon", "destination_name", "depart_time", "arrive_by")
    preferences = (*origin, *destination, depart_time, arrive_by)
    with _write(db, create=True) as conn:
        old = _select(conn, name)
        if old is not None and tuple(old[k] for k in fields) == preferences:
            try:
                if _scope_on_row(old,origin,destination) == scope:
                    return _profile(old)
            except (ValueError, TypeError, KeyError):
                pass
        revision = uuid4().hex
        if old is not None:
            # A new point pair, label, or time preference invalidates the
            # old history rather than misattributing it to a different commute.
            conn.execute("DELETE FROM point_commute_history WHERE name=?", (name,))
        conn.execute("""
            INSERT INTO point_commutes(name,mode,origin_lat,origin_lon,origin_name,
                destination_lat,destination_lon,destination_name,depart_time,arrive_by,revision,
                network,bus_transfers,access_points)
            VALUES (?,'multimodal',?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
              origin_lat=excluded.origin_lat,origin_lon=excluded.origin_lon,
              origin_name=excluded.origin_name,destination_lat=excluded.destination_lat,
              destination_lon=excluded.destination_lon,destination_name=excluded.destination_name,
              depart_time=excluded.depart_time,arrive_by=excluded.arrive_by,revision=excluded.revision,
              network=excluded.network,bus_transfers=excluded.bus_transfers,access_points=excluded.access_points
        """, (name, *preferences, revision, *scope))
        return _profile(_select(conn, name))


def get_point_commute(db, name):
    name = _name(name)
    with _read(db) as conn:
        return _profile(_select(conn, name))


def list_point_commutes(db):
    with _read(db) as conn:
        if not _has_table(conn, "point_commutes"):
            return []
        return [_profile(row) for row in conn.execute("SELECT * FROM point_commutes ORDER BY name")]


def forget_point_commute(db, name, expected_revision=None):
    name = _name(name)
    # Don't initialize an unrelated legacy database for a missing profile.
    with _read(db) as conn:
        if _select(conn, name) is None:
            return False
    with _write(db) as conn:
        if not _has_table(conn, "point_commutes"):
            return False
        if expected_revision is not None:
            return conn.execute("DELETE FROM point_commutes WHERE name=? AND revision=?", (name,expected_revision)).rowcount == 1
        return conn.execute("DELETE FROM point_commutes WHERE name=?", (name,)).rowcount == 1


def _enum(value, options):
    if not isinstance(value, str) or value not in options:
        raise ValueError("Invalid derived commute observation state.")
    return value


def _digest(value):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError("Invalid derived commute evidence hash.")
    return value.lower()


def _stamp(value, maximum=2**63-1):
    if type(value) is not int or not 0 < value <= maximum:
        raise ValueError("Invalid derived commute evidence timestamp.")
    return value


def _map(value, fields, convert):
    if not isinstance(value, dict):
        raise ValueError("Invalid derived commute evidence mapping.")
    # Reconstruct rather than copying: even nested, unexpected provider
    # fields, coordinates, identifiers or text are never persisted.
    return {key: convert(value[key]) for key in sorted(fields) if key in value}


def _count(value):
    if type(value) is not int or not 0 <= value <= 1_000_000:
        raise ValueError("Invalid derived commute evidence count.")
    return value


def sanitize_point_summary(summary, checked_at):
    """Strictly allowlisted evidence, safe to persist; no historical arrival estimate."""
    _stamp(checked_at)
    if not isinstance(summary, dict):
        raise ValueError("Invalid derived commute observation.")
    state = _enum(summary.get("decision_state"), DECISION_STATES)
    recommendation = _enum(summary.get("recommendation"), RECOMMENDATIONS)
    deadline = _enum(summary.get("deadline_status", "unknown"), DEADLINE_STATES)
    scoped = any(k in summary for k in ("network","bus_transfers","candidate_scope_key","search_truncated"))
    if scoped:
        network=summary.get("network")
        transfers=summary.get("bus_transfers")
        truncated=summary.get("search_truncated")
        if network != "bus_only" or type(transfers) is not int or transfers not in (0,1) or type(truncated) is not bool:
            raise ValueError("Invalid explicit bus observation scope.")
        candidate_scope=_digest(summary.get("candidate_scope_key"))
    route_ids, modes = summary.get("route_ids", []), summary.get("modes", [])
    if (not isinstance(route_ids, (list, tuple)) or not isinstance(modes, (list, tuple))
            or len(route_ids) != len(modes) or len(route_ids) > 2
            or any(not isinstance(r, str) or not _TOKEN.fullmatch(r) for r in route_ids)):
        raise ValueError("Invalid public route IDs in derived commute evidence.")
    modes = [_enum(mode, MODES) for mode in modes]
    if scoped:
        valid=(recommendation == "none" and not modes) or (recommendation == "bus" and
              (modes == ["bus"] or (transfers == 1 and modes == ["bus","bus"])))
        if not valid:
            raise ValueError("Bus-only recommendation does not match its transfer preference.")
    elif ((recommendation == "none" and modes) or
          (recommendation in MODES and modes != [recommendation]) or
          (recommendation == "mixed" and (len(modes) != 2 or set(modes) != MODES))):
        raise ValueError("Recommendation does not match its public route modes.")
    statuses = summary.get("evidence_statuses", [])
    if not isinstance(statuses, (list, tuple)) or len(statuses) > 16:
        raise ValueError("Invalid derived commute evidence statuses.")
    statuses = [_enum(status, EVIDENCE_STATES) for status in statuses]
    result = {
        "decision_state": state, "recommendation": recommendation,
        "route_ids": list(route_ids), "modes": modes, "deadline_status": deadline,
        "evidence_statuses": statuses,
        "counts": _map(summary.get("counts", {}), COUNT_FIELDS, _count),
        "source_timestamps": _map(summary.get("source_timestamps", {}), STAMP_FIELDS,
                                   lambda value: _stamp(value, checked_at)),
        "feed_sha256": _map(summary.get("feed_sha256", {}), MODES, _digest),
    }
    for key in ("walk_graph_sha256", "scope_key"):
        value = summary.get(key)
        if value is not None:
            result[key] = _digest(value)
    if scoped:
        if (set(result["feed_sha256"]) != {"bus"}
                or "walk_graph_sha256" not in result or "scope_key" not in result
                or set(result["source_timestamps"]) - {"vehicle_positions","trip_updates"}
                or state in {"metro_advisory_observed","alternative_due_to_advisory","metro_no_service_advisory_no_feasible_alternative"}
                or set(statuses) & {"no_relevant_advisory_observed","unknown_upstream_freshness","unknown_advisory_scope","relevant_advisory_observed","metro_no_service_advisory"}
                or result["counts"].get("matching_advisories",0) or result["counts"].get("advisory_no_service_candidates",0)):
            raise ValueError("Bus-only observation contains missing bus provenance or conflicting metro evidence.")
        result.update(network=network,bus_transfers=transfers,candidate_scope_key=candidate_scope,search_truncated=truncated)
    return result


def _signature(summary):
    # Volatile observation timestamps/counts do not redefine a recommendation.
    # Route order, static evidence scope, decision and deadline assessment do.
    payload = {key: summary.get(key) for key in (
        "decision_state", "recommendation", "route_ids", "modes", "deadline_status",
        "feed_sha256", "walk_graph_sha256", "scope_key",
    )}
    # Preserve legacy signature bytes; only explicit bus checks add scope.
    if "network" in summary:
        payload.update({k:summary[k] for k in ("network","bus_transfers","candidate_scope_key","search_truncated")})
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _summary_matches_profile(profile, summary):
    if profile is None:
        return False
    try:
        checked=_profile(profile)
    except (ValueError,TypeError,KeyError,OverflowError):
        return False
    network=checked.get("network")
    return (summary.get("network") == network and
            (network is None or summary.get("bus_transfers") == checked["bus_transfers"]))


def _history_row(row):
    try:
        stamp = _stamp(row["checked_at"])
        summary = sanitize_point_summary(json.loads(row["summary"]), stamp)
        signature = _signature(summary)
        if row["recommendation_signature"] != signature:
            return None
        return {"checked_at": stamp, "summary": summary, "recommendation_signature": signature}
    except (ValueError, TypeError, KeyError, OverflowError):
        # A malformed/tampered local history record is not evidence.
        return None


def record_point_observation(db, name, summary, checked_at, expected_revision=None):
    """Explicitly remember one derived check, including unchanged recommendations.

    An optional saved-profile revision protects a check racing an edit or
    forget/recreate. Newer wall-clock checks are allowed even if a finite
    provider source timestamp repeats. Same/older check timestamps are ignored.
    """
    name = _name(name)
    if expected_revision is not None and (not isinstance(expected_revision, str)
                                          or not _REVISION.fullmatch(expected_revision)):
        raise ValueError("Invalid saved point commute revision.")
    value = sanitize_point_summary(summary, checked_at)
    signature = _signature(value)
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    skip = {"recorded": False, "changed": False, "scope_changed": False,
            "note": "No saved point commute to remember."}
    # No creation, migration or write transaction on missing/legacy reads.
    with _read(db) as conn:
        if _select(conn, name) is None or not _has_table(conn, "point_commute_history"):
            return skip
    with _write(db) as conn:
        profile = _select(conn, name)
        if profile is None or not _has_table(conn, "point_commute_history"):
            return skip
        if expected_revision is not None and profile["revision"] != expected_revision:
            return {**skip, "note":"Saved point preferences changed; observation ignored."}
        if not _summary_matches_profile(profile,value) or (value.get("network") == "bus_only" and expected_revision is None):
            return {**skip, "note":"Observation scope or saved revision not authorized; observation ignored."}
        previous = conn.execute("""
            SELECT checked_at,summary,recommendation_signature
            FROM point_commute_history WHERE name=? ORDER BY checked_at DESC LIMIT 1
        """, (name,)).fetchone()
        if previous is not None and checked_at <= previous["checked_at"]:
            return {**skip, "note":"Older or repeated check ignored."}
        old_summary = _history_row(previous) if previous is not None else None
        before = old_summary["summary"] if old_summary is not None else None
        scope_changed = before is not None and any(
            before.get(k) != value.get(k) for k in
            ("route_ids", "modes", "feed_sha256", "walk_graph_sha256", "scope_key",
             "network", "bus_transfers", "candidate_scope_key", "search_truncated")
        )
        changed = old_summary is None or old_summary["recommendation_signature"] != signature
        conn.execute("""
            INSERT INTO point_commute_history(name,checked_at,summary,recommendation_signature)
            VALUES (?,?,?,?)
        """, (name, checked_at, encoded, signature))
        conn.execute("""
            DELETE FROM point_commute_history WHERE name=? AND checked_at NOT IN (
              SELECT checked_at FROM point_commute_history WHERE name=?
              ORDER BY checked_at DESC LIMIT ?
            )
        """, (name, name, MAX_HISTORY))
        return {
            "recorded": True, "changed": changed, "scope_changed": scope_changed,
            "recommendation_signature": signature,
            "note": ("Observation scope changed; comparisons may not be like-for-like." if scope_changed
                     else "Derived recommendation changed." if changed
                     else "Check remembered; recommendation unchanged."),
        }


def history_point_observations(db, name, limit=10):
    """Read newest-first bounded derived history without writing or initializing tables."""
    name = _name(name)
    if type(limit) is not int or not 1 <= limit <= MAX_HISTORY:
        raise ValueError("Invalid point commute history result limit.")
    with _read(db) as conn:
        if not _has_table(conn, "point_commute_history"):
            return []
        profile=_select(conn,name)
        if profile is None:
            return []
        rows = conn.execute("""
            SELECT checked_at,summary,recommendation_signature
            FROM point_commute_history WHERE name=? ORDER BY checked_at DESC LIMIT ?
        """, (name, limit))
        return [value for row in rows if (value := _history_row(row)) is not None and _summary_matches_profile(profile,value["summary"])]


def get_point_observation(db, name):
    rows = history_point_observations(db, name, 1)
    return rows[0] if rows else None
