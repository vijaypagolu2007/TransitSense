"""Read-only, bounded local point search with distinct place and transit-stop entries.

Landmarks retain the bundled OSM feature coordinates; indexed public transit stops
use the exact static GTFS stop ID and coordinate. Neither is street-address
geocoding, a verified building entrance, a walking path, or a live service claim.
No network requests, private data, query storage, or raw archive export.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import sqlite3
import unicodedata

from . import places
from .map_geometry import inside_bbox

MAX_INDEX_STOPS = 20_000
VERSION = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
BUS_SOURCE = "TGSRTC community static GTFS"
POINT_CATALOG_NOTE = (
    "Offline public place and indexed bus stop search; coverage is incomplete. "
    "Public place coordinates are map feature anchors, not addresses or verified "
    "entrances. Bus stop results are exact indexed boarding/alighting points, "
    "not a guarantee of boarding, walking access or current service."
)


def _safe_id(value):
    # Exact, public static ID only; never normalize the identifier used for routing.
    if (not isinstance(value, str) or not 1 <= len(value) <= 256
            or value != value.strip() or any(
                unicodedata.category(c)[0] == "C" or c in "<>" for c in value)):
        return None
    return value


def _stop_version(conn, mode):
    meta = dict(conn.execute(
        "SELECT key,value FROM metadata WHERE key IN ('mode','feed_version')"))
    version = meta.get("feed_version")
    if (meta.get("mode") != mode or not isinstance(version, str)
            or not VERSION.fullmatch(version)):
        return None
    return version


def _bus_version(conn):
    return _stop_version(conn, "bus")


@dataclass(frozen=True, slots=True)
class _BusRow:
    sid: str
    name: str
    key: str
    lat: float
    lon: float
    compact: str | None


@dataclass(frozen=True, slots=True)
class _PreparedStops:
    version: str
    row_budget: int
    rows: tuple[_BusRow, ...]


def _compact_letters(value: str) -> str | None:
    compact = value.replace(" ", "")
    if (not 5 <= len(compact) <= 100
            or any(unicodedata.category(c)[0] not in "LM" for c in compact)):
        return None
    return compact


def _required_columns(conn):
    # Verify required stop-time columns even if no matches exist.
    conn.execute("SELECT a.stop_id,a.arrival,a.departure,a.pickup_type,a.drop_off_type,t.trip_id,r.route_id "
                 "FROM stop_times a JOIN trips t ON t.trip_id=a.trip_id "
                 "JOIN routes r ON r.route_id=t.route_id LIMIT 0")


def _prepare_stops(conn, *, mode="bus"):
    """Immutable public static rows only; no query, result or private location."""
    if conn is None:
        return None
    try:
        version = _stop_version(conn, mode)
        if version is None:
            return None
        _required_columns(conn)
        raw_rows = conn.execute(
            "SELECT stop_id,name,lat,lon,location_type FROM stops LIMIT ?",
            (MAX_INDEX_STOPS + 1,)).fetchall()
        if len(raw_rows) > MAX_INDEX_STOPS:
            return None
        seen, duplicates = set(), set()
        prepared = []
        for sid, raw_name, lat, lon, location in raw_rows:
            sid = _safe_id(sid)
            if sid is None:
                continue
            if sid in seen:
                duplicates.add(sid)
            seen.add(sid)
            name = places._safe_name(raw_name)
            if (name is None or type(location) is not int or location != 0
                    or not inside_bbox(lat, lon)):
                continue
            key = places._key(name)
            prepared.append(_BusRow(sid, name, key, float(lat), float(lon),
                                    _compact_letters(key)))
        return _PreparedStops(version, MAX_INDEX_STOPS,
                              tuple(row for row in prepared if row.sid not in duplicates))
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return None


def _prepared_for(conn, supplied=None):
    # Check identity and required schema even on a warm cache hit; the caller
    # which owns a real file must additionally guard its before/after stat.
    if supplied is None:
        return _prepare_stops(conn)
    if conn is None or not isinstance(supplied, _PreparedStops):
        return None
    try:
        if supplied.version != _bus_version(conn) or supplied.row_budget != MAX_INDEX_STOPS:
            return None
        _required_columns(conn)
        return supplied
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return None


def _indexed_bus_matches(conn, query, normalized, limit, *, prepared=None):
    return _indexed_matches(conn, query, normalized, limit, "bus", _prepared_for(conn, prepared))


def _indexed_matches(conn, query, normalized, limit, mode, snapshot):
    """Return (availability, ranked matches); no query text enters SQL."""
    if snapshot is None:
        return False, []
    try:
        ranked = []
        exact_id = query.strip()
        for item in snapshot.rows:
            rank = -1 if exact_id == item.sid else places._match(normalized, item.key)
            if rank is not None:
                ranked.append((rank, item.key, item.sid, item))
        ranked.sort(key=lambda item: item[:3])
        matches = []
        for rank, _, sid, row in ranked:
            # Recheck actual eligibility against the open read-only database,
            # never the prepared rows. Availability is still dated at planning.
            if not conn.execute(
                "SELECT 1 FROM stop_times a JOIN trips t ON t.trip_id=a.trip_id "
                "JOIN routes r ON r.route_id=t.route_id WHERE a.stop_id=? AND "
                "(SELECT count(*) FROM trips x WHERE x.trip_id=t.trip_id)=1 AND "
                "(SELECT count(*) FROM routes x WHERE x.route_id=r.route_id)=1 AND "
                "((typeof(a.departure)='integer' AND a.departure>=0 "
                "AND (a.pickup_type IS NULL OR a.pickup_type=0)) OR "
                "(typeof(a.arrival)='integer' AND a.arrival>=0 "
                "AND (a.drop_off_type IS NULL OR a.drop_off_type=0))) LIMIT 1", (sid,)).fetchone():
                continue
            matches.append((rank, {
                "entry_type": f"indexed_{mode}_stop", "kind": f"{mode}_stop",
                "name": row.name, "lat": row.lat, "lon": row.lon,
                "stop_id": sid, "coordinate_basis": "indexed_stop_coordinate",
                "source": BUS_SOURCE if mode == "bus" else "Local metro static GTFS",
                "feed_version": snapshot.version,
            }))
            if len(matches) >= limit:
                break
        return True, matches
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return False, []


def search(query: str, limit: int = 10, *, bus_conn=None, prepared=None, include_metro=False, metro_conn=None) -> dict:
    """Search optional local public sources without mutating either index.

    Both sources retain geographically distinct results; same-name bus stops are
    not merged into landmarks or into one another. Shared matching rank selects
    exact/prefix/token matches first; equally matching public places precede
    bus stops. A typed exact stop ID matches only that exact public identifier.
    """
    normalized = places._validated_query(query, limit)
    note = POINT_CATALOG_NOTE
    if include_metro:
        note += " Metro coordinates can represent platforms or tracks, not verified entrances."
    if len(normalized) < 2:
        return {"status": "ok", "candidates": [],
                "availability": {"gazetteer": None, "bus_stops": None,
                                 **({"metro_stops": None} if include_metro else {})},
                "note": note}
    candidates = []
    try:
        # search_places already sorts by rank and stable public-place priority.
        for index, row in enumerate(places.search_places(query, limit)):
            candidates.append((places._match(normalized, places._key(row["name"])),
                               0, index, {"entry_type": "public_place", **row}))
        gazetteer_available = True
    except places.PlaceDataUnavailable:
        gazetteer_available = False
    bus_available, stops = _indexed_bus_matches(bus_conn, query, normalized, limit, prepared=prepared)
    for index, (rank, row) in enumerate(stops):
        candidates.append((rank, 1, index, row))
    availability = {"gazetteer": gazetteer_available, "bus_stops": bus_available}
    if include_metro:
        snapshot = _prepare_stops(metro_conn, mode="metro")
        available, stations = _indexed_matches(metro_conn, query, normalized, limit, "metro", snapshot)
        availability["metro_stops"] = available
        for index, (rank, row) in enumerate(stations):
            candidates.append((rank, 2, index, row))
    candidates.sort(key=lambda item: item[:3])
    return {
        "status": "ok" if any(availability.values()) else "unavailable",
        "candidates": [row for _, _, _, row in candidates[:limit]],
        "availability": availability,
        "note": note,
    }
