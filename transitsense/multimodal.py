"""Bounded Hyderabad pilot: mapped walks and one curated bus/metro change.

All searches are static calendar-qualified estimates. Straight-line distance is
used solely to shortlist exact indexed stops; only an actual pedestrian graph
route can qualify a walk or transfer. No inferred station pair or live ETA.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import math
import sqlite3
import time

from . import map_geometry, routing

INTERCHANGE_FILE = Path(__file__).resolve().parent.parent / ".transitsense" / "interchanges.json"
MAX_CONFIG_BYTES = 16 * 1024

# Limit work independently of how many stations are available. Candidate
# search uses exact indexed boarding points, not arbitrary route names.
MAX_NEARBY = 6
MAX_CANDIDATES = 3
MAX_ACCESS_M = 1800
MAX_TRANSFER_M = 600
MAX_ACCESS_SNAP_M = 30
MAX_TRANSFER_SNAP_M = 15
TRANSFER_BUFFER_SECONDS = 300
METRO_ACCESS_ALLOWANCE_SECONDS = 480
MAX_PILOT_PAIRS = 8
MAX_RESULTS = 6
SEARCH_BUDGET_SECONDS = 8.0
MAX_DIRECT_CHECKS = 36
MAX_WALK_CHECKS = 40
MODES = ("bus", "metro")
NOTES = [
    "Pilot only: direct bus-only, direct metro-only, or exactly one curated bus–metro interchange (in either direction). No exhaustive citywide multimodal routing.",
    "Walking is a mapped OpenStreetMap pedestrian-path estimate. Endpoint snap gaps are not drawn or guaranteed walkable; gate access, streets, accessibility, and conditions are not verified.",
    "Metro GTFS coordinates may represent platforms/track rather than entrances. A mapped outdoor path near that coordinate does not verify actual entry, exit or internal station movement. Each metro station entry/exit includes an assumed eight-minute allowance.",
    "Mixed transfer requires an explicitly configured local facility and an independently mapped outdoor walking path, plus an assumed five-minute change buffer (separate from the station allowance), not a measured or guaranteed connection.",
    "Schedules, headway windows and mapped walk times are planning estimates, not verified live arrivals or punctuality.",
]


def _instant(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime) or value.utcoffset() is None:
        return None
    return value.astimezone(routing.IST)


def _point(value):
    if not isinstance(value, dict):
        return None
    lat, lon = value.get("lat"), value.get("lon")
    if not map_geometry.inside_bbox(lat, lon):
        return None
    result = {"lat": float(lat), "lon": float(lon)}
    for key in ("name", "stop_id"):
        if isinstance(value.get(key), str):
            result[key] = value[key][:160]
    return result


def _unique_fields(items):
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("Duplicate interchange field")
    return fields


def _load_interchanges():
    """Read only the local file, with no cached or built-in fallback."""
    path = INTERCHANGE_FILE
    try:
        if path.resolve() != path or not path.is_file():
            return ()
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_CONFIG_BYTES:
            return ()
        with path.open("rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        if len(raw) != info.st_size:
            return ()
        rows = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    except (OSError, RuntimeError, ValueError):
        return ()

    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PILOT_PAIRS:
        return ()
    required = {"bus_stop_sha256", "metro_stop_sha256", "facility", "source"}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != required:
            return ()
        if not all(isinstance(v, str) and v.isprintable() and v == v.strip() for v in row.values()):
            return ()
        pair = row["bus_stop_sha256"], row["metro_stop_sha256"]
        if pair in seen or not all(re.fullmatch("[0-9a-f]{64}", value) for value in pair):
            return ()
        if not 1 <= len(row["facility"]) <= 120:
            return ()
        if not re.fullmatch(r"https://(?:ltmetro\.com/stations/[a-z0-9-]{1,100}/?|example\.invalid/facility)", row["source"]):
            return ()
        seen.add(pair)
    return rows


def _local_transfers(catalogue, bus_conn, metro_conn, budget):
    """Resolve the entire configured set within the existing search budget."""
    records = [dict(r) for r in catalogue[:MAX_PILOT_PAIRS] if isinstance(r, dict)]
    for mode, conn in (("metro", metro_conn), ("bus", bus_conn)):
        key, digest = mode + "_stop_id", mode + "_stop_sha256"
        wanted = {r[digest] for r in records if isinstance(r.get(digest), str) and key not in r}
        if not wanted:
            continue
        matches = {}
        try:
            for index, (stop_id,) in enumerate(conn.execute("SELECT stop_id FROM stops")):
                if index % 256 == 0 and not budget.allow():
                    return ()
                if not isinstance(stop_id, str):
                    continue
                fingerprint = sha256(stop_id.encode("utf-8")).hexdigest()
                if fingerprint in wanted:
                    matches[fingerprint] = stop_id
                    if len(matches) == len(wanted):
                        break
        except sqlite3.Error:
            # Missing data cannot establish a pilot interchange.
            return ()
        if len(matches) != len(wanted):
            return ()
        for record in records:
            if key not in record and isinstance(record.get(digest), str):
                record[key] = matches.get(record[digest])
        records = [r for r in records if r.get(key)]
        if not records:
            break
    return records


def _stop(conn, stop_id):
    row = conn.execute(
        "SELECT stop_id,name,lat,lon FROM stops WHERE stop_id=? AND EXISTS("
        "SELECT 1 FROM stop_times WHERE stop_times.stop_id=stops.stop_id)",
        (stop_id,)).fetchone()
    if row is None:
        return None
    return _point(dict(zip(("stop_id", "name", "lat", "lon"), row)))


def _feed_metadata(conn):
    fields = {"mode", "source", "feed_version", "sha256", "built_at", "coverage",
              "routes", "stops", "trips", "stop_times", "indexed_stop_policy"}
    out = {str(k): str(v) for k, v in conn.execute("SELECT key,value FROM metadata")
           if k in fields and isinstance(v, str)}
    if "source" in out and not out["source"].startswith(("http://", "https://")):
        out["source"] = "Local GTFS index"
    return out


def _walk(graph, start, end, maximum, max_snap_m):
    """Validate the graph contract without ever filling gaps with straight lines."""
    try:
        result = graph.route(start, end, max_distance_m=maximum, max_snap_m=max_snap_m)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return None
    if not isinstance(result, dict) or result.get("type") != "osm_pedestrian_path":
        return None
    path = result.get("path")
    values = [result.get(k) for k in
              ("distance_m", "estimated_seconds", "origin_snap_m", "destination_snap_m")]
    if (not isinstance(path, list) or not 1 <= len(path) <= 30000
            or any(type(v) is not int or v < 0 for v in values)
            or any(_point(p) is None for p in path)):
        return None
    distance, seconds, snap_a, snap_b = values
    if distance + snap_a + snap_b > maximum or snap_a > max_snap_m or snap_b > max_snap_m:
        return None
    # Validate endpoints against graph's reported snap distances (metre
    # rounding tolerance). It must not substitute a path at another location.
    first, last = path[0], path[-1]
    if (map_geometry.distance_m(start["lat"], start["lon"], first["lat"], first["lon"]) > snap_a + 2
            or map_geometry.distance_m(end["lat"], end["lon"], last["lat"], last["lon"]) > snap_b + 2
            or (distance > 0 and len(path) < 2)
            or distance + 2 < map_geometry.distance_m(first["lat"], first["lon"], last["lat"], last["lon"])
            or (distance + snap_a + snap_b > 0 and seconds <= 0)):
        return None
    evidence = result.get("evidence")
    if not isinstance(evidence, dict) or not all(isinstance(evidence.get(k), str) and evidence[k]
            for k in ("source", "snapshot", "sha256", "attribution", "license_url")):
        return None
    return {**result, "path": [{"lat": float(p["lat"]), "lon": float(p["lon"])} for p in path],
            "from": start, "to": end}


def _nearby(conn, graph, place, direction, budget):
    if not budget.allow():
        return []
    shortlist = map_geometry.nearby_stops(conn, place["lat"], place["lon"], limit=MAX_NEARBY)
    candidates = []
    for raw in shortlist:
        if raw["distance_m"] > MAX_ACCESS_M:
            continue
        stop = _point(raw)
        if stop is None:
            continue
        a, b = (place, stop) if direction == "access" else (stop, place)
        if not budget.walk():
            break
        walk = _walk(graph, a, b, MAX_ACCESS_M, MAX_ACCESS_SNAP_M)
        if walk is not None:
            candidates.append((stop, walk))
    candidates.sort(key=lambda item: (item[1]["estimated_seconds"], item[1]["distance_m"],
                                      item[0]["stop_id"]))
    return candidates[:MAX_CANDIDATES]


class _WorkBudget:
    """Soft deadline checked between bounded graph/schedule calls.

    A call already in progress is allowed to finish; report partial search
    explicitly rather than silently claiming the candidates are exhaustive.
    """
    def __init__(self):
        self.started = time.monotonic()
        self.direct_calls = 0
        self.walk_calls = 0
        self.truncated = False
        self.reason = None

    def _stop(self, reason):
        self.truncated = True
        if self.reason is None:
            self.reason = reason
        return False

    def allow(self):
        if time.monotonic() - self.started >= SEARCH_BUDGET_SECONDS:
            return self._stop("search_time_budget")
        return True

    def direct(self):
        if not self.allow():
            return False
        if self.direct_calls >= MAX_DIRECT_CHECKS:
            return self._stop("direct_schedule_call_budget")
        self.direct_calls += 1
        return True

    def walk(self):
        if not self.allow():
            return False
        if self.walk_calls >= MAX_WALK_CHECKS:
            return self._stop("mapped_walk_call_budget")
        self.walk_calls += 1
        return True

    def summary(self):
        # Recheck after the last bounded call; it may have exceeded soft limit.
        self.allow()
        return {"search_truncated": self.truncated,
                "truncation_reason": self.reason,
                "elapsed_seconds": round(time.monotonic()-self.started, 3),
                "search_budget_seconds": SEARCH_BUDGET_SECONDS,
                "max_direct_schedule_checks": MAX_DIRECT_CHECKS,
                "max_mapped_walk_checks": MAX_WALK_CHECKS,
                "direct_schedule_checks": self.direct_calls,
                "mapped_walk_checks": self.walk_calls}


def _bounds(leg, side):
    raw = leg.get(side + "_window")
    if raw is None:
        stamp = _instant(leg.get(side))
        return (stamp, stamp) if stamp is not None else None
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    a, b = map(_instant, raw)
    return (a, b) if a is not None and b is not None and a <= b else None


def _timed_walk(walk, kind, begin, station_access=None):
    allowance = METRO_ACCESS_ALLOWANCE_SECONDS if station_access else 0
    elapsed = walk["estimated_seconds"] + allowance
    end = begin + timedelta(seconds=elapsed)
    out = {**walk, "kind": kind, "departure": begin.isoformat(),
           "arrival": end.isoformat(), "timing_basis": "mapped_walk_estimate",
           "elapsed_seconds": elapsed, "station_access_allowance_seconds": allowance}
    if station_access:
        out["station_access_kind"] = station_access
        out["station_access_note"] = (
            "Mapped outdoor path near an indexed metro stop; entrance/platform connection is unverified. "
            "Eight-minute station access/exit allowance is assumed, not measured.")
    return out, end


def _leg_basis(legs):
    for basis in ("frequency_estimated", "schedule_approximate", "frequency_exact"):
        if any(leg.get("timing_basis") == basis for leg in legs):
            return basis
    return legs[0].get("timing_basis", "schedule_approximate")


def _signature(j):
    return tuple((leg["mode"], leg["trip_id"], leg["from_sequence"], leg["to_sequence"],
                  leg["service_date"], leg.get("departure") or tuple(leg.get("departure_window", ())))
                 for leg in j["legs"])


def plan_multimodal(bus_conn, metro_conn, walk_graph, origin, destination,
                    depart, arrive_by=None, limit=3, transfers=None, *, bus_only=False, bus_transfers=0):
    """Compare bounded direct and one-interchange options using actual graph paths.

    Returns exact transit legs separately from access/transfer/egress walking
    segments. The latest arrival from headway windows is used when deciding
    whether a change can fit and when comparing a deadline. An earlier arrival
    is not guaranteed, and a missed deadline remains explicitly labelled.
    """
    active_modes = ("bus",) if bus_only is True else MODES
    notes = ([("Pilot only: direct bus or one exact same-indexed-stop bus change with mapped access/egress; no metro or guessed transfer path. Minimum wait is five minutes or a stricter explicit GTFS rule." if bus_transfers == 1 else "Pilot only: direct bus with mapped access and egress walks; metro and interchanges are not searched."), NOTES[1], NOTES[4]]
             if bus_only is True else list(NOTES))
    base = {"status": "unsupported", "journeys": [], "notes": notes,
            "timing_scope": "static_schedule_headway_and_mapped_walk_estimates",
            "live_status": "not_evaluated", "evidence": {},
            "coverage": {"network_scope": "bus_only"} if bus_only is True else {}}
    origin, destination, depart = _point(origin), _point(destination), _instant(depart)
    deadline = _instant(arrive_by) if arrive_by is not None else None
    if (type(bus_transfers) is not int or bus_transfers not in (0, 1) or (bus_transfers and bus_only is not True)):
        return {**base, "status": "invalid_request", "error": "bus_transfers must be 0 or 1, and one transfer is only supported for the explicit bus-only scope."}
    if (type(bus_only) is not bool or origin is None or destination is None or depart is None
            or (arrive_by is not None and deadline is None)
            or type(limit) is not int or not 1 <= limit <= MAX_RESULTS
            or (origin["lat"], origin["lon"]) == (destination["lat"], destination["lon"])):
        return {**base, "status": "invalid_request",
                "error": "Choose two distinct Hyderabad locations, timezone-aware departure/deadline, and 1–6 options." if type(bus_only) is bool else "bus_only must be true or false."}
    base.update(origin=origin, destination=destination, depart_at=depart.isoformat(),
                arrive_by=deadline.isoformat() if deadline else None)
    if walk_graph is None or not getattr(walk_graph, "available", False):
        return {**base, "reason": ("Mapped walking graph unavailable; no bus+walk route is claimed." if bus_only else "Mapped walking graph unavailable; no walking or mixed-mode route is claimed.")}
    connections = {"bus": bus_conn} if bus_only else {"bus": bus_conn, "metro": metro_conn}
    budget = _WorkBudget()
    try:
        if any(conn is None for conn in connections.values()):
            return {**base, "reason": ("The indexed bus schedule is required for the direct bus+walk pilot." if bus_only else "Both indexed bus and metro schedules are required for pilot comparison.")}
        evidence = {mode: _feed_metadata(conn) for mode, conn in connections.items()}
        base["evidence"] = evidence
        access = {mode: _nearby(conn, walk_graph, origin, "access", budget) for mode, conn in connections.items()}
        egress = {mode: _nearby(conn, walk_graph, destination, "egress", budget) for mode, conn in connections.items()}
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        return {**base, "reason": ("Indexed bus schedule or mapped walking data unavailable; no bus+walk route is claimed." if bus_only else "Indexed schedule or walking data unavailable; no mixed-mode route is claimed.")}
    base["coverage"] = {"max_access_egress_m": MAX_ACCESS_M, "max_transfer_m": MAX_TRANSFER_M,
                        "max_candidates_per_mode": MAX_CANDIDATES,
                        "max_access_snap_m": MAX_ACCESS_SNAP_M,"max_transfer_snap_m": MAX_TRANSFER_SNAP_M,
                        "candidate_access_counts": {m: len(access.get(m, ())) for m in MODES},
                        "candidate_egress_counts": {m: len(egress.get(m, ())) for m in MODES},
                        "supported_transfer_directions": []}
    if bus_only:
        base["coverage"]["network_scope"] = "bus_only"
        base["coverage"]["max_bus_transfers"] = bus_transfers
        if bus_transfers:
            base["network"] = "bus_only"
            base["bus_transfers"] = bus_transfers
            base["coverage"]["same_stop_transfer_searches"] = 0
            base["coverage"]["same_stop_transfer_checks"] = 0
    horizon = depart + timedelta(seconds=routing.SEARCH_SECONDS)
    candidates = []
    direct_cache = {}
    pair_cache = {}
    coverage = base["coverage"]

    def direct(mode, a, b, ready):
        if a["stop_id"] == b["stop_id"] or ready > horizon or not budget.allow():
            return None
        sid, tid = a["stop_id"], b["stop_id"]
        pair = (mode, sid, tid)
        conn = connections[mode]
        # Cheap exact-trip feasibility guard: skip costly schedule scans when
        # no indexed trip can serve the stop pair in the required order.
        if pair not in pair_cache:
            try:
                exists = conn.execute(
                    "SELECT 1 FROM stop_times a JOIN stop_times b ON a.trip_id=b.trip_id "
                    "AND a.sequence<b.sequence WHERE a.stop_id=? AND b.stop_id=? LIMIT 1",
                    (sid, tid)).fetchone()
                pair_cache[pair] = exists is not None
            except sqlite3.Error:
                return None
        if not pair_cache[pair]:
            return None
        key = (pair, ready.isoformat())
        if key not in direct_cache:
            if not budget.direct():
                return None
            try:
                result = routing.plan_journeys(conn, sid, tid, ready, max_transfers=0, limit=1)
                journeys = result.get("journeys", [])
                raw = journeys[0]["legs"][0] if result.get("status") == "ok" and journeys else None
                leg = {**raw, "mode": mode} if isinstance(raw, dict) else None
                dep, arr = (_bounds(leg, "departure"), _bounds(leg, "arrival")) if leg else (None, None)
                if (leg is None or leg.get("from_stop_id") != sid or leg.get("to_stop_id") != tid
                        or not dep or not arr or dep[0] < ready or dep[1] > horizon
                        or arr[0] < dep[0] or arr[1] < dep[1] or arr[1] > horizon):
                    leg = None
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, IndexError):
                leg = None
            direct_cache[key] = leg
        return direct_cache[key]

    def collect(mode, legs, walks, transfer=None):
        final = _bounds(legs[-1], "arrival")
        egress_seconds = walks[-1]["elapsed_seconds"]
        low, high = (t + timedelta(seconds=egress_seconds) for t in final)
        if high > horizon:
            return
        deadline_status = ("not_requested" if deadline is None else
                           "schedule_suggests_within_deadline" if high <= deadline else
                           "schedule_suggests_after_deadline")
        j = {"mode": mode, "legs": legs, "walks": walks,
             "depart_at": depart.isoformat(),
             "arrival": high.isoformat() if low == high else None,
             "arrival_window": [low.isoformat(), high.isoformat()],
             "scheduled_deadline_status": deadline_status,
             "deadline": {"arrive_by": deadline.isoformat() if deadline else None,
                          "status": deadline_status,
                          "note": "Conservative latest schedule and mapped walking estimate; not a guarantee."},
             "transfers": len(legs)-1,
             "timing_basis": _leg_basis(legs), "live_status": "not_evaluated",
             "route_validity": ("static_network_and_conditional_metro_access" if any(
                 leg["mode"] == "metro" for leg in legs) else "static_network_and_mapped_walk_supported"),
             "evidence": {m: evidence[m] for m in active_modes if any(leg["mode"] == m for leg in legs)},
             "total_walk_distance_m": sum(w["distance_m"] for w in walks),
             "total_walk_estimated_seconds": sum(w["estimated_seconds"] for w in walks),
             "total_station_access_allowance_seconds": sum(w["station_access_allowance_seconds"] for w in walks)}
        if transfer is not None:
            j["transfer"] = transfer
            j["route_validity"] = ("static_network_with_same_stop_bus_transfer" if transfer.get("kind") == "same_stop_wait"
                                   else "static_network_with_curated_interchange_conditional_station_access")
        candidates.append(j)

    # Reserve early search capacity for all modes: test one feasible direct
    # schedule pair per mode, then curated mixed interchanges, then remaining
    # direct pairs. This prevents a large bus fan-out consuming the whole
    # bounded budget before the mixed option is considered.
    direct_tasks = {m: [] for m in active_modes}
    for mode in active_modes:
        for a, walk_a in access[mode]:
            aw, ready = _timed_walk(walk_a, "access", depart, "entry" if mode == "metro" else None)
            for b, walk_b in egress[mode]:
                direct_tasks[mode].append((a, b, aw, ready, walk_b))
        direct_tasks[mode].sort(key=lambda t: (t[2]["elapsed_seconds"]+t[4]["estimated_seconds"],
                                               t[0]["stop_id"],t[1]["stop_id"]))

    def run_direct_task(mode, task):
        a, b, aw, ready, walk_b = task
        leg = direct(mode, a, b, ready)
        if leg is None:
            return
        ew, _ = _timed_walk(walk_b, "egress", _bounds(leg, "arrival")[1],
                            "exit" if mode == "metro" else None)
        collect(mode, [leg], [aw, ew])

    def proven_bus_leg(raw, earliest):
        if not isinstance(raw, dict):
            return None
        leg = {**raw, "mode": "bus"}
        if any(not isinstance(leg.get(k), str) or not leg[k] for k in ("trip_id", "route_id", "from_stop_id", "to_stop_id", "service_date")):
            return None
        if (type(leg.get("from_sequence")) is not int or type(leg.get("to_sequence")) is not int
                or leg["from_sequence"] >= leg["to_sequence"] or leg["from_stop_id"] == leg["to_stop_id"]):
            return None
        if leg.get("timing_basis") not in ("schedule", "schedule_approximate", "frequency_exact", "frequency_estimated"):
            return None
        try:
            if datetime.strptime(leg["service_date"], "%Y-%m-%d").date().isoformat() != leg["service_date"]:
                return None
            trip = bus_conn.execute("SELECT t.route_id,t.direction_id FROM trips t JOIN routes r ON r.route_id=t.route_id WHERE t.trip_id=?", (leg["trip_id"],)).fetchone()
            board = bus_conn.execute("SELECT stop_id,pickup_type,departure FROM stop_times WHERE trip_id=? AND sequence=?", (leg["trip_id"],leg["from_sequence"])).fetchone()
            alight = bus_conn.execute("SELECT stop_id,drop_off_type,arrival FROM stop_times WHERE trip_id=? AND sequence=?", (leg["trip_id"],leg["to_sequence"])).fetchone()
            if (trip is None or trip[0] != leg["route_id"] or trip[1] != leg.get("direction_id")
                    or board is None or board[0] != leg["from_stop_id"] or board[1] not in (None,0) or board[2] is None
                    or alight is None or alight[0] != leg["to_stop_id"] or alight[1] not in (None,0) or alight[2] is None):
                return None
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            return None
        dep, arr = _bounds(leg,"departure"), _bounds(leg,"arrival")
        if (not dep or not arr or dep[0] < earliest or dep[1] > horizon or arr[0] < dep[0]
                or arr[1] < dep[1] or arr[1] > horizon):
            return None
        for side, bounds in (("departure",dep),("arrival",arr)):
            if leg.get(side) is not None and (_instant(leg[side]) != bounds[0] or bounds[0]!=bounds[1]):
                return None
        return leg, dep, arr

    def run_bus_transfer_task(task):
        a,b,aw,ready,walk_b=task
        if a["stop_id"] == b["stop_id"] or ready > horizon or not budget.direct():
            return
        coverage["same_stop_transfer_searches"] += 1
        try:
            result = routing.plan_journeys(bus_conn,a["stop_id"],b["stop_id"],ready,max_transfers=1,limit=3,same_stop_only=True)
            scan=result.get("same_stop_transfer_search",{})
            if type(scan.get("checks")) is int:
                coverage["same_stop_transfer_checks"] += scan["checks"]
            if scan.get("truncated") is True:
                budget._stop("same_stop_transfer_scan_budget")
            for raw in result.get("journeys",[]) if result.get("status") == "ok" else []:
                legs=raw.get("legs")
                if not isinstance(legs,list) or not 1<=len(legs)<=2:
                    continue
                first=proven_bus_leg(legs[0],ready)
                if first is None or first[0]["from_stop_id"] != a["stop_id"]:
                    continue
                l1,_,arr1=first
                if len(legs)==1:
                    if l1["to_stop_id"] != b["stop_id"]:
                        continue
                    ew,_=_timed_walk(walk_b,"egress",arr1[1]);collect("bus",[l1],[aw,ew]);continue
                tr=raw.get("transfer")
                if not isinstance(tr,dict) or tr.get("basis") not in ("same_stop_assumed_buffer","gtfs_transfer","gtfs_transfer_assumed_buffer"):
                    continue
                seconds=tr.get("min_transfer_seconds")
                stop=l1["to_stop_id"]
                if (type(seconds) is not int or not TRANSFER_BUFFER_SECONDS<=seconds<=routing.SEARCH_SECONDS
                        or tr.get("from_stop_id")!=stop or tr.get("to_stop_id")!=stop):
                    continue
                loc=bus_conn.execute("SELECT location_type FROM stops WHERE stop_id=?",(stop,)).fetchone()
                if loc is None or loc[0] not in (None,0):
                    continue
                second=proven_bus_leg(legs[1],arr1[1]+timedelta(seconds=seconds))
                if second is None:
                    continue
                l2,dep2,arr2=second
                if l2["from_stop_id"]!=stop or l2["to_stop_id"]!=b["stop_id"] or l2["trip_id"]==l1["trip_id"]:
                    continue
                wait=int((dep2[0]-arr1[1]).total_seconds())
                if wait<seconds:
                    continue
                transfer={"kind":"same_stop_wait","from_mode":"bus","to_mode":"bus",
                    "from_stop_id":stop,"to_stop_id":stop,"buffer_seconds":seconds,"min_transfer_seconds":seconds,
                    "station_access_allowance_seconds":0,"actual_minimum_wait_seconds":wait,
                    "departure":arr1[1].isoformat(),"arrival":dep2[0].isoformat(),"basis":tr["basis"],
                    "note":"Wait at the same exact indexed bus stop. Minimum five-minute assumed floor or stricter explicit GTFS rule; interval uses conservative schedule bounds. Access, actual service and connection are unverified. No transfer walk is inferred."}
                ew,_=_timed_walk(walk_b,"egress",arr2[1]);collect("bus",[l1,l2],[aw,ew],transfer)
        except (OSError,sqlite3.Error,ValueError,TypeError,KeyError,IndexError):
            return

    transfer_tasks=list(direct_tasks.get("bus",[])) if bus_only and bus_transfers else []

    for mode in active_modes:
        before = budget.direct_calls
        while direct_tasks[mode] and budget.allow() and budget.direct_calls == before:
            run_direct_task(mode, direct_tasks[mode].pop(0))

    # Reserve one bounded same-stop transfer search after the first direct attempt.
    if transfer_tasks and budget.allow():
        run_bus_transfer_task(transfer_tasks.pop(0))

    catalogue = () if bus_only else (_load_interchanges() if transfers is None else transfers)
    if isinstance(catalogue, (list, tuple)):
        checked_pairs = set()
        resolved = _local_transfers(catalogue, bus_conn, metro_conn, budget)
        if not bus_only and transfers is None:
            coverage["interchanges_configured"] = bool(resolved)
            if not resolved:
                notes.append("Bus-metro changes disabled. Local configuration is missing, invalid or unmatched.")
        for record in resolved:
            if not budget.allow():
                break
            if not isinstance(record, dict):
                continue
            bus_id, metro_id = record.get("bus_stop_id"), record.get("metro_stop_id")
            source, facility = record.get("source"), record.get("facility")
            if (not all(isinstance(x, str) and x for x in (bus_id, metro_id, source, facility))
                    or not source.startswith("https://") or (bus_id, metro_id) in checked_pairs):
                continue
            checked_pairs.add((bus_id, metro_id))
            try:
                bus, metro = _stop(bus_conn, bus_id), _stop(metro_conn, metro_id)
            except sqlite3.Error:
                continue
            if not bus or not metro:
                continue
            for first_mode, second_mode, change_a, change_b in (
                    ("bus", "metro", bus, metro), ("metro", "bus", metro, bus)):
                if not access[first_mode] or not egress[second_mode]:
                    continue
                if not budget.walk():
                    break
                transfer_walk = _walk(walk_graph, change_a, change_b, MAX_TRANSFER_M, MAX_TRANSFER_SNAP_M)
                if transfer_walk is None:
                    continue
                transfer = {"facility": facility, "source": source,
                            "from_stop_id": change_a["stop_id"], "to_stop_id": change_b["stop_id"],
                            "from_mode": first_mode, "to_mode": second_mode,
                            "facility_note": record.get("facility_note", "Locally configured pairing. Stop access and entrances are unverified."),
                            "buffer_seconds": TRANSFER_BUFFER_SECONDS,
                            "station_access_allowance_seconds": METRO_ACCESS_ALLOWANCE_SECONDS,
                            "basis": "locally_configured_facility_mapped_outdoor_walk_assumed_buffers",
                            "note": "Facility reference and mapped outdoor pedestrian path; metro entry/exit and internal access are unverified. Eight-minute station allowance plus five-minute transfer buffer are separate estimates."}
                coverage["supported_transfer_directions"].append(transfer)
                # Earliest conservative arrival at the exact transfer already
                # dominates every later first leg to the same facility.
                first_options = []
                for a, walk_a in access[first_mode]:
                    aw, ready = _timed_walk(walk_a, "access", depart, "entry" if first_mode == "metro" else None)
                    leg_a = direct(first_mode, a, change_a, ready)
                    if leg_a:
                        first_options.append((_bounds(leg_a, "arrival")[1], aw["estimated_seconds"],
                                              a["stop_id"], leg_a, aw))
                if not first_options:
                    continue
                first_options.sort(key=lambda item: item[:3])
                arrival_a, _, _, leg_a, aw = first_options[0]
                tw, walk_end = _timed_walk(transfer_walk, "transfer", arrival_a, "exit" if first_mode == "metro" else "entry")
                ready_b = walk_end + timedelta(seconds=TRANSFER_BUFFER_SECONDS)
                for b, walk_b in egress[second_mode]:
                    leg_b = direct(second_mode, change_b, b, ready_b)
                    if leg_b is None:
                        continue
                    ew, _ = _timed_walk(walk_b, "egress", _bounds(leg_b, "arrival")[1], "exit" if second_mode == "metro" else None)
                    collect("mixed", [leg_a, leg_b], [aw, tw, ew], transfer)

    # Fill the rest of the bounded direct comparison after the mixed search.
    for mode in active_modes:
        for task in direct_tasks[mode]:
            if not budget.allow():
                break
            run_direct_task(mode, task)

    for task in transfer_tasks:
        if not budget.allow():
            break
        run_bus_transfer_task(task)

    # Best of each available mode first (so a comparison is meaningful), then
    # additional unique options if requested. Within each group use latest
    # conservative arrival, not shortest straight-line distance.
    def rank(j):
        return (_instant(j["arrival_window"][1]), j["transfers"],
                j["total_walk_estimated_seconds"], repr(_signature(j)))
    unique = {}
    for j in candidates:
        key = _signature(j)
        if key not in unique or rank(j) < rank(unique[key]):
            unique[key] = j
    ordered = sorted(unique.values(), key=rank)
    selected = []
    seen_modes = set()
    for j in ordered:
        group=(j["mode"],j["transfers"]) if bus_only and bus_transfers else j["mode"]
        if group not in seen_modes:
            selected.append(j)
            seen_modes.add(group)
    if len(selected) < limit:
        chosen = {_signature(j) for j in selected}
        selected.extend(j for j in ordered if _signature(j) not in chosen)
    base["journeys"] = sorted(selected[:limit], key=rank)
    base["status"] = "ok" if base["journeys"] else "no_route"
    coverage.update(budget.summary())
    if coverage["search_truncated"]:
        base["notes"].append("Search stopped at its work/time budget. Returned options are supported but partial; other routes may exist.")
    if not base["journeys"]:
        base["reason"] = ("No supported option was found before the search work/time budget; other routes may exist."
                          if coverage["search_truncated"] else
                          (("No direct or exact same-stop bus journey was supported by both the indexed schedule and mapped pedestrian paths in this bounded pilot." if bus_transfers else "No direct bus journey was supported by both the indexed schedule and mapped pedestrian paths in this bounded pilot.") if bus_only else "No direct or one-interchange journey was supported by both the indexed schedule and mapped pedestrian paths in this bounded pilot."))
    return base
