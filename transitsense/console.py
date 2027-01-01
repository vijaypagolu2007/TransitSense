"""Framework-independent, local browser service for TransitSense Hyderabad.

Everything here is synchronous and user initiated. The schedule database is
opened read-only. Only explicit save/forget/remember requests may update local
memory. The browser cannot select a file, upstream URL, provider credential,
or arbitrary tool. Live feed payloads are kept only in a short process-local
cache and never returned raw or written to storage. Explicit map snapshots
return only fresh, identity-free coordinate observations for local use.
"""
from __future__ import annotations

from contextlib import closing, nullcontext, ExitStack
from datetime import datetime, time as wall_time, timedelta
from pathlib import Path
from threading import Lock, RLock
from inspect import signature
import math
import hashlib
import os
import re
import sqlite3
import time
import unicodedata

from . import agent, commutes, decisions, evidence, gtfs, routing, map_geometry, map_snapshot, places, shape_geometry, search_limits
from .gemini import GeminiModel
from .watch_session import WatchSessions
from .auto_watch import AutoWatch
from .live import BUS_MAX_AGE, fresh, get_json


MODES = {"bus", "metro"}
SOURCE_INTERVAL_SECONDS = 30
MAX_QUESTION = 500


class BadRequest(ValueError):
    """Expected input rejection; the message is safe for the local browser."""


class Unavailable(RuntimeError):
    """A required local resource is unavailable; no underlying error is shown."""


def _fields(payload, required, optional=()):
    if (not isinstance(payload, dict) or not set(required) <= payload.keys()
            or set(payload) - set(required) - set(optional)):
        raise BadRequest("Request fields do not match this action.")


def _text(value, label, limit=256, *, allow_blank=False):
    if (not isinstance(value, str) or len(value) > limit
            or (not allow_blank and not value.strip())
            or any(unicodedata.category(ch).startswith("C") for ch in value)):
        raise BadRequest(f"Invalid {label}.")
    return value


def _mode(value):
    if not isinstance(value, str) or value not in MODES:
        raise BadRequest("Mode must be bus or metro.")
    return value


def _boolean(payload, key, default=False):
    value = payload.get(key, default)
    if type(value) is not bool:
        raise BadRequest(f"{key} must be true or false.")
    return value


def _local_time(value, label):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise BadRequest(f"{label} must be HH:MM.")
    try:
        parsed = wall_time.fromisoformat(value)
    except ValueError:
        raise BadRequest(f"{label} must be HH:MM.") from None
    if len(value) != 5 or parsed.isoformat(timespec="minutes") != value:
        raise BadRequest(f"{label} must be HH:MM.")
    return value


def _instant(value):
    if not isinstance(value, str) or not value or len(value) > 64 or "T" not in value:
        raise BadRequest("Departure must be a dated ISO time (India time or an explicit UTC offset).")
    try:
        parsed = datetime.fromisoformat(value)
        return (parsed.replace(tzinfo=routing.IST) if parsed.utcoffset() is None
                else parsed.astimezone(routing.IST))
    except (ValueError, OverflowError):
        raise BadRequest("Invalid departure date or time.") from None


def _auto_instant(value):
    """Strict dated automatic-pilot input; don't normalize malformed offsets."""
    if not isinstance(value,str) or re.fullmatch(
            r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]'
            r'(?::[0-5][0-9](?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])?',value) is None:
        raise BadRequest("Use a dated ISO time with a valid local time, Z, or ±HH:MM UTC offset.")
    return _instant(value)


def _deadline(saved, depart):
    if not saved.get("arrive_by"):
        return None
    result = datetime.combine(depart.date(), wall_time.fromisoformat(saved["arrive_by"]), routing.IST)
    # Only an explicitly saved overnight preference rolls its deadline forward.
    if saved.get("depart_time") and saved["arrive_by"] < saved["depart_time"]:
        result += timedelta(days=1)
    return result


def _safe_metadata(metadata):
    keys = {"mode", "source", "feed_version", "sha256", "built_at", "coverage",
            "routes", "stops", "trips", "stop_times", "excluded_trips",
            "crossing_trips", "outside_trips", "missing_time_rows", "calendar",
            "calendar_dates", "frequencies", "transfers", "indexed_stop_policy"}
    out = {k: v for k, v in metadata.items() if k in keys and isinstance(v, str)}
    # Do not show an internal or user-specific filesystem path in browser JSON.
    if "source" in out and not out["source"].startswith(("https://", "http://")):
        out["source"] = "Local GTFS index"
    if (out.get("mode"), out.get("sha256")) in shape_geometry._PINNED_ARCHIVES:
        out["pinned_schedule"] = True
    return out


def _end_time(journey):
    try:
        leg = journey["legs"][-1]
        value = leg.get("arrival") or (leg.get("arrival_window") or [None])[-1]
        return _instant(value) if value else None
    except (KeyError, IndexError, TypeError, BadRequest):
        return None


def _add_names(conn, journey, shape_dir=None):
    for leg in journey["legs"]:
        row = conn.execute("SELECT short_name,long_name FROM routes WHERE route_id=?",
                           (leg["route_id"],)).fetchone()
        if row:
            leg["route_number"], leg["route_name"] = row
        for side in ("from", "to"):
            stop = conn.execute("SELECT name FROM stops WHERE stop_id=?",
                                (leg[side + "_stop_id"],)).fetchone()
            if stop:
                leg[side + "_stop_name"] = stop[0]
        schematic = map_geometry.leg_geometry(conn, leg)
        leg["geometry"] = schematic
        if schematic is not None and shape_dir is not None:
            # Optional local shape sidecar must match this static index exactly.
            # Missing or mismatched sources never prevent scheduled routing.
            try:
                geometry = shape_geometry.load_shape_geometry(conn, leg, schematic, shape_dir)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
                geometry = None
            if geometry is not None:
                leg["geometry"] = geometry
    journey["evidence"] = _safe_metadata(journey.get("evidence", {}))
    return journey


def _v7_graph_provenance(graph, digest):
    """Read public, validated graph provenance, including refresh basis."""
    from . import walking
    if digest is None:
        return None
    with graph._open() as conn:
        metadata = dict(conn.execute("SELECT key,value FROM metadata"))
    if (not walking._valid_metadata(metadata) or metadata.get("sha256") != digest
            or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                metadata.get("snapshot", ""))):
        raise Unavailable("Local mapped walking source provenance could not be verified.")
    # The returned walk proof contains the sanitized base source fields.
    # The independent sidecar metadata carries refresh timestamp/basis.
    base = {key: metadata[key] for key in
            ("source", "snapshot", "sha256", "attribution", "license_url")}
    refresh = {}
    if digest != walking.SOURCE_SHA256:
        if (metadata.get("snapshot_basis") not in
                ("server_last_modified", "retrieval_time_not_source_age")
                or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
                                    metadata.get("retrieved_at", ""))):
            raise Unavailable("Local refreshed walking source provenance could not be verified.")
        refresh = {key: metadata[key] for key in ("snapshot_basis", "retrieved_at")}
    return base, refresh


def _verify_v7_point_walk(walk, a, b, start, kind, graph_evidence, meta, point_limit=30, *, automatic=False):
    """Recheck returned geometry, local source, endpoint identity and timing.

    The core already verifies directed graph edges. This boundary neither
    runs a second route search nor infers connectivity from coordinates.
    """
    from . import walking
    keys = ("distance_m", "mapped_distance_m", "estimated_seconds", "mapped_walk_seconds",
            "origin_snap_m", "destination_snap_m", "assumed_gap_seconds",
            "elapsed_seconds", "station_access_allowance_seconds")
    if (not isinstance(walk, dict) or walk.get("kind") != kind
            or walk.get("from") != a or walk.get("to") != b
            or any(type(walk.get(k)) is not int or walk[k] < 0 for k in keys)
            or walk["station_access_allowance_seconds"] != 0
            or walk["distance_m"] != walk["mapped_distance_m"]
            or walk["estimated_seconds"] != walk["mapped_walk_seconds"]
            or walk["elapsed_seconds"] != walk["mapped_walk_seconds"] + walk["assumed_gap_seconds"]
            or _auto_instant(walk["departure"]) != start):
        raise Unavailable("Local walking endpoint or timing could not be verified.")
    for point in (walk["from"], walk["to"]):
        if not map_geometry.inside_bbox(point.get("lat"), point.get("lon")):
            raise Unavailable("Local walking endpoint could not be verified.")
    endpoint_a = (a["lat"], a["lon"])
    endpoint_b = (b["lat"], b["lon"])
    if walk.get("type") == "exact_indexed_stop":
        stop = b if kind == "access" else a
        expected_source = {
            "source": meta.get("source", "Local GTFS index"),
            "feed_version": meta["feed_version"], "sha256": meta["sha256"],
            "stop_id": stop.get("stop_id"), "coordinate_basis": "exact_indexed_stop_coordinate",
        }
        if (kind not in ("access", "egress") or endpoint_a != endpoint_b
                or walk.get("path") != [] or any(walk[k] for k in keys)
                or walk.get("evidence") != expected_source
                or walk.get("timing_basis") != "exact_indexed_stop_coordinate"):
            raise Unavailable("Exact indexed-stop endpoint could not be verified.")
    else:
        path = walk.get("path")
        if (walk.get("type") != "osm_pedestrian_path"
                or walk.get("timing_basis") != "mapped_walk_estimate"
                or not isinstance(path, list) or not 2 <= len(path) <= walking.MAX_PATH_POINTS
                or any(not isinstance(n, dict) or set(n) != {"lat", "lon"} or
                       not map_geometry.inside_bbox(n["lat"], n["lon"]) for n in path)):
            raise Unavailable("Mapped walking proof could not be verified.")
        points = [(n["lat"], n["lon"]) for n in path]
        dist = walk["mapped_distance_m"]
        seconds = walk["mapped_walk_seconds"]
        offsets = (walk["origin_snap_m"], walk["destination_snap_m"])
        limits = (point_limit if kind == "access" else 30, point_limit if kind == "egress" else 30)
        maximum = 600 if kind == "transfer" else 1800
        gaps = (walking.distance_m(endpoint_a, points[0]), walking.distance_m(points[-1], endpoint_b))
        segments = [walking.distance_m(x, y) for x, y in zip(points, points[1:])]
        metres = math.fsum(segments)
        elapsed = walk["elapsed_seconds"]
        expected = (min(math.ceil(metres / walking.WALK_MPS), elapsed) if automatic
                    else math.ceil(dist / walking.WALK_MPS))
        if (dist <= 0 or seconds != expected
                or any(max(x, y) > limit for x, y, limit in zip(offsets, gaps, limits)) or
                any(abs(x - y) > .51 for x, y in zip(offsets, gaps))
                or any(not math.isfinite(x) or not 0 < x <= 5000 for x in segments)
                or abs(metres - dist) > .51 + .02 * len(segments)
                or metres + sum(gaps) > maximum + 1e-6
                or graph_evidence is None or graph_evidence != walk.get("evidence")):
            raise Unavailable("Mapped walking distance or source could not be verified.")
        # The graph's estimate may round up by another second compared with
        # the conservative rounded-gap estimate. Recheck that allowed bound.
        base_gap = math.ceil((sum(offsets) + 1) / walking.WALK_MPS)
        max_raw = math.ceil((min(dist + .51, metres + .02 * len(segments)) +
                             sum(gaps) + 1e-6) / walking.WALK_MPS)
        maximum_elapsed = max(seconds + base_gap, max_raw)
        minimum_elapsed = seconds + base_gap
        if kind == "transfer":
            # A confirmed change needs the full graph time and the buffer.
            minimum_elapsed = max(minimum_elapsed, math.ceil((metres + sum(gaps) - 1e-6) / walking.WALK_MPS))
        if automatic:
            # Independently check the graph's single unrounded estimate.
            low = max(0., dist - .51, metres - .02 * len(segments))
            minimum_elapsed = math.ceil((low + sum(gaps) - 1e-6) / walking.WALK_MPS)
            maximum_elapsed = max_raw
        if not minimum_elapsed <= elapsed <= maximum_elapsed:
            raise Unavailable("Mapped walking gap allowance could not be verified.")
    end = start + timedelta(seconds=walk["elapsed_seconds"])
    if _auto_instant(walk["arrival"]) != end:
        raise Unavailable("Local walking arrival could not be verified.")
    return end


def _verify_v7_point_journey(conn, journey, origin, destination, depart,
                             deadline, allow_transfer, graph_evidence, meta, endpoint_limits=(30, 30), *, automatic=False):
    """Independently pin a candidate's exact stops and complete time chain."""
    from .bus_walk_transfer_policy import get_stop, transfer_rule, transfer_timing, validate_leg
    try:
        legs, walks = journey["legs"], journey["walks"]
        if (journey.get("mode") != "bus" or journey.get("depart_at") != depart.isoformat()
                or type(journey.get("transfers")) is not int
                or journey["transfers"] != len(legs) - 1
                or len(legs) == 2 and not allow_transfer):
            raise Unavailable("Local bus journey scope could not be verified.")
        start = get_stop(conn, legs[0]["from_stop_id"])
        end = get_stop(conn, legs[-1]["to_stop_id"])
        if start is None or end is None:
            raise Unavailable("Local bus stop identity could not be verified.")
        ready = _verify_v7_point_walk(walks[0], origin, start, depart, "access", graph_evidence, meta, endpoint_limits[0], automatic=automatic)
        first = validate_leg(conn, legs[0], start["stop_id"], legs[0]["to_stop_id"], ready)
        if first is None:
            raise Unavailable("Local dated bus leg could not be verified.")
        bus_arrival = first[1]
        if len(legs) == 2:
            a = get_stop(conn, legs[0]["to_stop_id"])
            b = get_stop(conn, legs[1]["from_stop_id"])
            if (a is None or b is None or len({start["stop_id"], a["stop_id"], b["stop_id"], end["stop_id"]}) != 4
                    or legs[0]["trip_id"] == legs[1]["trip_id"]):
                raise Unavailable("Exact bus transfer endpoints could not be verified.")
            transfer_ready = _verify_v7_point_walk(walks[1], a, b, first[1], "transfer", graph_evidence, meta)
            second = validate_leg(conn, legs[1], b["stop_id"], end["stop_id"], transfer_ready)
            rule = transfer_rule(conn, a, b)
            timing = transfer_timing(walks[1], rule, first[1], second[0], stops=(a, b)) if second else None
            tr = journey.get("transfer")
            if (timing is None or not isinstance(tr, dict) or tr.get("kind") != "walking_stop_change"
                    or tr.get("from_stop_id") != a["stop_id"] or tr.get("to_stop_id") != b["stop_id"]
                    or tr.get("from_mode") != "bus" or tr.get("to_mode") != "bus"
                    or type(tr.get("station_access_allowance_seconds")) is not int
                    or tr["station_access_allowance_seconds"] != 0
                    or any(type(tr.get(k)) is not type(v) or tr[k] != v for k, v in timing.items())):
                raise Unavailable("Local bus transfer wait could not be verified.")
            bus_arrival = second[1]
        elif journey.get("transfer") is not None:
            raise Unavailable("Unexpected transfer on a direct bus journey.")
        arrival = _verify_v7_point_walk(walks[-1], end, destination, bus_arrival, "egress", graph_evidence, meta, endpoint_limits[1], automatic=automatic)
        stamp = arrival.isoformat()
        deadline_status = ("not_requested" if deadline is None else
                           "schedule_suggests_within_deadline" if arrival <= deadline else
                           "schedule_suggests_after_deadline")
        expected = {
            "total_walk_distance_m": sum(w["mapped_distance_m"] for w in walks),
            "total_walk_estimated_seconds": sum(w["mapped_walk_seconds"] for w in walks),
            "total_assumed_gap_seconds": sum(w["assumed_gap_seconds"] for w in walks),
            "total_station_access_allowance_seconds": 0,
        }
        due = journey.get("deadline")
        if (arrival > depart + timedelta(seconds=routing.SEARCH_SECONDS)
                or journey.get("arrival") != stamp or journey.get("arrival_window") != [stamp, stamp]
                or journey.get("scheduled_deadline_status") != deadline_status
                or not isinstance(due, dict) or due.get("status") != deadline_status
                or due.get("arrive_by") != (deadline.isoformat() if deadline else None)
                or any(type(journey.get(k)) is not int or journey[k] != v for k, v in expected.items())
                or journey.get("timing_basis") != ("schedule_approximate" if any(
                    leg.get("timing_basis") == "schedule_approximate" for leg in legs) else "schedule")
                or journey.get("route_validity") != ("static_network_with_verified_walking_transfer"
                    if len(legs) == 2 else "static_network_and_mapped_walk_supported")):
            raise Unavailable("Local final arrival or deadline could not be verified.")
        signature = tuple((leg["trip_id"], leg["service_date"], leg["from_sequence"], leg["to_sequence"])
                          for leg in legs)
        return (arrival, len(legs) - 1, expected["total_walk_estimated_seconds"], signature)
    except (BadRequest, TypeError, ValueError, KeyError, OverflowError, IndexError, AttributeError):
        raise Unavailable("Local point journey evidence could not be verified.") from None


class _ScopedModel:
    """Defend the explicitly chosen saved profile, even against bad tool calls."""

    def __init__(self, delegate, saved, depart, deadline, live):
        self.delegate = delegate
        self.saved = saved
        self.depart = depart
        self.deadline = deadline
        self.live = live

    @staticmethod
    def _reject():
        # The core agent will reject this unallowlisted action before executing
        # any tool. Never echo model-supplied data or exception strings.
        return {"name": "invalid_scope", "args": {}}

    def next_action(self, question, declarations, history):
        visible = [d for d in declarations
                   if d["name"] != "search_stops" and (self.live or d["name"] != "check_live")]
        action = self.delegate.next_action(question, visible, history)
        if not isinstance(action, dict) or not isinstance(action.get("args"), dict):
            return self._reject()
        name, args = action.get("name"), action["args"]
        if name == "get_commute":
            return action if args == {"name": self.saved["name"]} else self._reject()
        if name == "plan_journey":
            if not any(h["name"] == "get_commute"
                       and h["result"].get("status") == "ok"
                       and h["args"].get("name") == self.saved["name"] for h in history):
                return self._reject()
            if any(args.get(key) != self.saved[key] for key in ("mode", "origin_id", "destination_id")):
                return self._reject()
            cap = args.get("max_transfers", self.saved["max_transfers"])
            if type(cap) is not int or cap != self.saved["max_transfers"]:
                return self._reject()
            try:
                if _instant(args.get("depart_at")) != self.depart:
                    return self._reject()
                if "arrive_by" in args:
                    value = args["arrive_by"]
                    if self.deadline is None:
                        return self._reject()
                    if isinstance(value, str) and len(value) == 5:
                        value = datetime.combine(self.depart.date(),
                                                 wall_time.fromisoformat(value), routing.IST).isoformat()
                    if _instant(value) != self.deadline:
                        return self._reject()
            except (ValueError, TypeError, BadRequest):
                return self._reject()
            return action
        if name == "check_live":
            # A selected named-commute check needs only the first feasible
            # itinerary; all provider sources are cached inside one request.
            return action if self.live and args == {"journey_id": "J1"} else self._reject()
        if name == "finish":
            return action  # Validates real journey IDs in the core agent.
        return self._reject()


class ConsoleService:
    """Read-only state plus explicitly initiated, bounded console actions."""

    def __init__(self, index_dir, memory_db, clock=None, live_factory=None, model_factory=None, shape_dir=None, walk_dir=None, watch_clock=None):
        self.index_dir = Path(index_dir)
        self.memory_db = Path(memory_db)
        self.shape_dir = Path(shape_dir if shape_dir is not None else os.environ.get("TRANSITSENSE_SHAPE_DIR", ".transitsense/shapes"))
        self.walk_dir = Path(walk_dir if walk_dir is not None else os.environ.get("TRANSITSENSE_WALK_DIR", ".transitsense/walk"))
        self.clock = clock
        self.live_factory = live_factory
        self.model_factory = model_factory
        # Serialize checks/actions so concurrent tabs cannot race the shared
        # provider throttle or save a snapshot after its commute was edited.
        self._actions = RLock()
        self._cache_lock = Lock()
        self._source_cache = {}
        self._public_stop_cache = None  # Under _actions; immutable public static rows only.
        self._watches = WatchSessions(watch_clock)
        self._auto_watch = AutoWatch(wall=self._epoch, monotonic=watch_clock)
        self._auto_watch_context = None

    def _now(self):
        value = datetime.now(routing.IST) if self.clock is None else self.clock()
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.astimezone(routing.IST)
        if type(value) in (int, float) and math.isfinite(value):
            return datetime.fromtimestamp(value, routing.IST)
        raise Unavailable("Invalid clock.")

    def _epoch(self):
        return int(self._now().timestamp())

    def _purge(self):
        now = time.monotonic()
        with self._cache_lock:
            self._source_cache = {url: record for url, record in self._source_cache.items()
                                  if now - record[0] < SOURCE_INTERVAL_SECONDS}

    def _fetch(self, url):
        if url not in (*evidence.SOURCES, map_snapshot.BUS_STATUS):
            raise BadRequest("Unsupported live source.")
        with self._cache_lock:
            now = time.monotonic()
            cached = self._source_cache.get(url)
            if cached is not None and now - cached[0] < SOURCE_INTERVAL_SECONDS:
                return cached[1]
            try:
                raw = get_json(url)
                if not isinstance(raw, dict):
                    raw = None
            except Exception:
                # Failed retrievals are cached briefly too, preventing a retry
                # storm. LiveEvidence treats None as an unknown source.
                raw = None
            self._source_cache[url] = (time.monotonic(), raw)
            return raw

    def _new_live(self, fetch_guard=None):
        fetcher = self._fetch if fetch_guard is None else lambda url: self._fetch(url) if fetch_guard() else None
        if self.live_factory is None:
            return evidence.LiveEvidence(fetcher=fetcher, clock=self._epoch)
        # Injected test adapters may accept the same keywords or use a
        # zero-argument fixture factory. Inspect, don't retry a failed call.
        try:
            signature(self.live_factory).bind(fetcher=fetcher, clock=self._epoch)
        except (TypeError, ValueError):
            return self.live_factory()
        return self.live_factory(fetcher=fetcher, clock=self._epoch)

    def _configured(self):
        return bool(
            os.environ.get("GEMINI_API_KEY", "").strip() and os.environ.get("GEMINI_MODEL", "").strip())

    def _index(self, mode, *, catalog_only=False):
        mode = _mode(mode)
        path = self.index_dir / (mode + ".sqlite3")
        if not path.is_file():
            raise Unavailable("The selected schedule index is not available. Build or reuse that mode's index first.")
        conn = None
        try:
            conn = gtfs.open_index(path)
            metadata = dict(conn.execute("SELECT key,value FROM metadata"))
            if metadata.get("mode") != mode or not gtfs.has_schedule_tables(conn, require_service=not catalog_only):
                raise Unavailable("The schedule index is incompatible with its selected mode.")
            return conn
        except Exception:
            if conn is not None:
                conn.close()
            raise Unavailable("The selected schedule index could not be read.") from None

    def _named(self, saved):
        result = dict(saved)
        try:
            with closing(self._index(saved["mode"])) as conn:
                for side in ("origin", "destination"):
                    row = conn.execute("SELECT name FROM stops WHERE stop_id=?",
                                       (saved[side + "_id"],)).fetchone()
                    result[side + "_name"] = row[0] if row else None
        except (Unavailable, sqlite3.Error):
            result["origin_name"] = result["destination_name"] = None
        return result

    def state(self):
        self._purge()
        indexes = {}
        for mode in ("bus", "metro"):
            try:
                with closing(self._index(mode)) as conn:
                    metadata = _safe_metadata(dict(conn.execute("SELECT key,value FROM metadata")))
                indexes[mode] = {"available": True, "metadata": metadata}
            except Unavailable:
                indexes[mode] = {"available": False, "metadata": {}}
            except sqlite3.Error:
                indexes[mode] = {"available": False, "metadata": {}}
        try:
            profiles = [self._named(saved) for saved in commutes.list_commutes(self.memory_db)]
            result = {"status": "ok", "indexes": indexes, "commutes": profiles,
                      "model_configured": self._configured(), "now": self._now().isoformat()}
        except (ValueError, OSError, sqlite3.Error, Unavailable):
            result = {"status": "unavailable", "error": "Local commute memory could not be read.",
                      "indexes": indexes, "commutes": [], "model_configured": self._configured(),
                      "now": None}
        try:
            from . import point_commutes
            result["point_commutes"] = point_commutes.list_point_commutes(self.memory_db)
        except (OSError,sqlite3.Error,ValueError,RuntimeError):
            result["point_commutes"] = []
            result["point_memory_error"] = "Local point-commute memory is unavailable."
        # Cheap read-only availability indicator; never build/download here.
        try:
            from .walking import WalkingGraph
            result["walking_available"] = bool(WalkingGraph(graph_dir=self.walk_dir).available)
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            result["walking_available"] = False
        return result

    def _saved(self, name):
        profile = commutes.get_commute(self.memory_db, _text(name, "commute name", 100).strip())
        if profile is None:
            raise BadRequest("Unknown saved commute.")
        return profile

    def _depart(self, payload, saved):
        if payload.get("depart_at") not in (None, ""):
            return _instant(payload["depart_at"])
        if saved.get("depart_time"):
            return datetime.combine(self._now().date(), wall_time.fromisoformat(saved["depart_time"]), routing.IST)
        raise BadRequest("Choose a departure date/time or save a preferred departure time.")

    def _search(self, payload):
        _fields(payload, {"mode", "query"})
        mode, query = _mode(payload["mode"]), _text(payload["query"], "stop query")
        with closing(self._index(mode)) as conn:
            candidates = gtfs.search_stops(conn, query, limit=10)
        return {"status": "ok", "mode": mode, "query": query, "candidates": candidates}

    def _places(self, payload):
        """Offline public named features only; no typed query leaves this app."""
        _fields(payload, {"query"}, {"limit"})
        query = _text(payload["query"], "place query", 100).strip()
        limit = payload.get("limit", 10)
        if type(limit) is not int or not 1 <= limit <= 10:
            raise BadRequest("Place result limit must be between 1 and 10.")
        try:
            candidates = places.search_places(query, limit)
        except places.PlaceDataUnavailable:
            raise Unavailable("The local named-place map data is unavailable.") from None
        except ValueError:
            raise BadRequest("Enter a valid public place name.") from None
        return {"status": "ok", "candidates": candidates, "note": places.PLACE_SEARCH_NOTE}

    def _point_catalog(self, payload):
        """Literal transit-stop lookup; fuzzy suggestions remain places and buses only."""
        _fields(payload, {"query"}, {"limit", "suggestions", "include_metro"})
        include_metro = _boolean(payload, "include_metro")
        query = _text(payload["query"], "point query", 120, allow_blank=True)
        limit = payload.get("limit", 10)
        suggestions = payload.get("suggestions", False)
        if type(suggestions) is not bool:
            raise BadRequest("Spelling suggestions must be explicitly true or false.")
        if suggestions:
            from .point_discovery import search
        else:
            from .point_catalog import search
        try:
            normalized = places._validated_query(query, limit)
        except ValueError:
            raise BadRequest("Enter a valid public place or bus stop name.") from None
        if include_metro and not suggestions:
            from . import point_catalog

            def search(query, limit, **kwargs):
                if len(normalized) >= 2:
                    try:
                        with closing(self._index("metro")) as metro:
                            return point_catalog.search(query, limit, include_metro=True, metro_conn=metro, **kwargs)
                    except Unavailable:
                        pass
                return point_catalog.search(query, limit, include_metro=True, **kwargs)

        # No schedule file or gazetteer is opened for a too-short query.
        if len(normalized) < 2:
            return search(query, limit)
        from . import point_catalog
        def source_signature():
            path = (self.index_dir / "bus.sqlite3").resolve(strict=True)
            # Do not reuse snapshots of a source which may have unapplied writes.
            for suffix in ("-wal", "-journal"):
                journal = path.with_name(path.name + suffix)
                try:
                    journal.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise Unavailable("Local bus source is changing.")
            st = path.stat()
            if not path.is_file():
                raise Unavailable("Local bus source is unavailable.")
            # Windows can report creation time as ctime. A SQLite commit
            # can therefore evade stat-only invalidation if mtime is restored.
            # Read the file change counter from the public database header.
            with path.open("rb") as stream:
                header = stream.read(28)
            if len(header) != 28 or not header.startswith(b"SQLite format 3\x00"):
                raise Unavailable("Local bus source is unavailable.")
            return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
                    st.st_ctime_ns, header[24:28])

        # dispatch serializes this operation with other console actions, so a
        # snapshot cannot be replaced by a concurrent request in this service.
        with self._actions:
            try:
                before = source_signature()
                with closing(self._index("bus")) as conn:
                    version = point_catalog._bus_version(conn)
                    key = (before, version, point_catalog.MAX_INDEX_STOPS)
                    cached = self._public_stop_cache
                    prepared = (cached[1] if cached is not None and cached[0] == key
                                else point_catalog._prepare_stops(conn))
                    if prepared is None:
                        raise Unavailable("Local bus source is unavailable.")
                    result = search(query, limit, bus_conn=conn, prepared=prepared)
                    # Both the physical source generation and validated version
                    # must still match. Never emit a mixed-generation result.
                    if key != (source_signature(), point_catalog._bus_version(conn),
                               point_catalog.MAX_INDEX_STOPS):
                        raise Unavailable("Local bus source changed during search.")
                    if not result["availability"]["bus_stops"]:
                        raise Unavailable("Local bus source is unavailable.")
                if before != source_signature():
                    raise Unavailable("Local bus source changed during search.")
                self._public_stop_cache = (key, prepared)
                return result
            except (Unavailable, OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
                self._public_stop_cache = None
                # Missing/busy/changed bus index is independent of the gazetteer.
                return search(query, limit)

    @staticmethod
    def _point_inputs(payload, *, automatic=False):
        def point(value):
            _fields(value, {"lat", "lon"}, {"name", "stop_id", "metro_stop_id"} if automatic else {"name"})
            lat, lon = value["lat"], value["lon"]
            if not map_geometry.inside_bbox(lat, lon):
                raise BadRequest("Choose a point within the Hyderabad demonstration area.")
            name = _text(value.get("name", "Map point"), "point name", 160).strip()
            if any(ch in "<>" for ch in name):
                raise BadRequest("Invalid point name.")
            point = {"lat": float(lat), "lon": float(lon), "name": name}
            if "stop_id" in value and "metro_stop_id" in value:
                raise BadRequest("Choose one exact bus or metro stop per endpoint.")
            for key, mode in (("stop_id", "bus"), ("metro_stop_id", "metro")):
                if key in value:
                    point[key] = _text(value[key], mode + " stop ID")
            return point

        origin, destination = point(payload["origin"]), point(payload["destination"])
        if (origin["lat"], origin["lon"]) == (destination["lat"], destination["lon"]):
            raise BadRequest("Choose distinct starting and destination points.")
        depart = _auto_instant(payload["depart_at"])
        by = payload.get("arrive_by")
        if by is None or by == "":
            deadline = None
        elif isinstance(by, str) and len(by) == 5:
            deadline = datetime.combine(depart.date(), wall_time.fromisoformat(
                _local_time(by, "Arrival deadline")), routing.IST)
        else:
            deadline = _auto_instant(by)
        if deadline is not None and not timedelta(0) < deadline - depart <= timedelta(hours=24):
            raise BadRequest("Arrival deadline must be later and within one day.")

        return origin, destination, depart, deadline

    def _point_sources(self, *, include_shapes=True):
        files = [self.index_dir / "bus.sqlite3", self.walk_dir / "walk.sqlite3"]
        if include_shapes:
            files.append(self.shape_dir / "bus-shapes.sqlite3")
        return self._source_signatures(files)

    @staticmethod
    def _source_signatures(files):
        rows = []
        for file in files:
            # Static indexes must be quiescent. WAL/rollback journal
            # changes can evade the main file's stat. Do not pin -shm,
            # which may change from reader activity alone.
            for suffix in ("-wal", "-journal"):
                journal = file.with_name(file.name + suffix)
                try:
                    journal.stat()
                except FileNotFoundError:
                    pass
                else:
                    raise Unavailable("Local transit source has an active journal; close writers and retry.")
            try:
                st = file.stat()
                rows.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
            except FileNotFoundError:
                rows.append(None)
        return tuple(rows)

    def _recommend(self, payload):
        """One time budget covers discovery, schedules and walking changes."""
        from . import multimodal
        with search_limits.search(multimodal.SEARCH_BUDGET_SECONDS,
                                  shape_grace=shape_geometry.OUTPUT_GRACE_SECONDS) as window:
            answer = self._recommend_local(payload, window)
            coverage = answer["coverage"]
            coverage["schedule_pass_elapsed_seconds"] = coverage.get("elapsed_seconds", 0)
            coverage["elapsed_seconds"] = round(time.monotonic() - window.start, 3)
            return answer

    def _recommend_local(self, payload, window):
        from . import multimodal
        from .walking import WalkingGraph
        from .walk_to_stops import _digest
        from .bus_walk_transfer_policy import get_stop
        _fields(payload, {"origin", "destination", "depart_at"},
                {"arrive_by", "allow_transfer", "snap_screening", "transport"})
        transport = _mode(payload["transport"]) if "transport" in payload else None
        allow = _boolean(payload, "allow_transfer", True)
        screening = _boolean(payload, "snap_screening", True)
        origin, destination, depart, deadline = self._point_inputs(payload, automatic=True)
        sources = {}

        def pin(file):
            # Validate only sources actually used. A busy optional sidecar
            # must not suppress a supported direct journey on another feed.
            try:
                stamp = self._source_signatures([file])[0]
            except (OSError, Unavailable):
                return False
            if stamp is None:
                return False
            sources[file] = stamp
            return True

        walk_file = self.walk_dir / "walk.sqlite3"
        graph = WalkingGraph(self.walk_dir) if pin(walk_file) else None
        digest = _digest(graph)
        if not digest:
            graph = None
            sources.pop(walk_file, None)
        with ExitStack() as stack:
            conns = {}
            notes = []
            for mode, key in (("bus", "stop_id"), ("metro", "metro_stop_id")):
                if transport and transport != mode and key not in origin and key not in destination:
                    continue
                path = self.index_dir / (mode + ".sqlite3")
                if pin(path):
                    try:
                        conns[mode] = stack.enter_context(closing(self._index(mode)))
                        continue
                    except Unavailable:
                        sources.pop(path, None)
                notes.append(mode.capitalize() + " disabled: local schedule unavailable.")
            if not conns and transport:
                raise Unavailable("The requested transport schedule is unavailable. Choose another filter.")
            if not conns:
                raise Unavailable("No local schedule is available. Build or restore a bus or metro index.")
            bus = conns.get("bus")
            for point in (origin, destination):
                for key, mode in (("stop_id", "bus"), ("metro_stop_id", "metro")):
                    if key not in point:
                        continue
                    stop = get_stop(conns[mode], point[key]) if mode in conns else None
                    if not stop or any(point[k] != stop[k] for k in ("lat", "lon")):
                        raise BadRequest(f"The selected {mode} stop no longer matches the index. Search again or pick a map point.")
            if graph is None:
                notes.append("Walking index unavailable. Only exact indexed coordinates can be compared.")
            elif graph.direction_policy == "1":
                notes.append("This walking index predates additional directional access checks. "
                             "Check local restrictions and crossings before travel.")
            # The other index may validate a chosen endpoint, but must
            # never supply a transit leg when the user filtered it out.
            if transport:
                if transport not in conns:
                    raise Unavailable("The requested transport schedule is unavailable. Choose another filter.")
                conns = {transport: conns[transport]}
                bus = conns.get("bus")
                notes.append(f"Transport filter: {transport} only.")
            transfers = None
            if allow and len(conns) == 2 and graph and not pin(multimodal.INTERCHANGE_FILE):
                transfers = ()
                notes.append("Bus-metro changes disabled. No readable local interchange configuration.")
            result = multimodal.plan_multimodal(bus, conns.get("metro"), graph, origin, destination,
                                                depart, deadline, limit=6, automatic=True, bus_transfers=int(allow),
                                                direct_walk=transport is None, transfers=transfers)
            if result["status"] not in ("ok", "no_route"):
                raise Unavailable("Local schedule or walking data could not be verified. Check the indexes.")
            cov = result["coverage"]

            def truncate(reason):
                cov["search_truncated"] = True
                if not cov.get("truncation_reason"):
                    cov["truncation_reason"] = reason
                if reason not in cov["truncation_reasons"]:
                    cov["truncation_reasons"].append(reason)

            if bus is not None and graph is not None and allow and not window.stopped():
                notes.append("Walking changes sample fixed-schedule departures within two hours and "
                             "arrivals within four hours of reaching the first stop.")
                try:
                    extra = self._walking_changes(payload, origin, destination, screening)
                except (Unavailable, sqlite3.Error, OSError):
                    extra = None
                if extra is None or extra["status"] == "unavailable":
                    truncate(window.stopped() or "walking_change_unavailable")
                else:
                    cov["walking_changes"] = extra["coverage"]
                    if extra["coverage"]["search_truncated"]:
                        truncate("walking_change_search_partial")
                    result["journeys"].extend(extra["journeys"])
            if window.stopped():
                truncate(window.reason)
            result["notes"].extend(notes)
            answer = multimodal.recommendation(result, depart, deadline, allow, graph is not None)
            # Only returned legs need names and geometry. Keep the schedule
            # transaction pinned for these small indexed reads on timeout.
            for conn in conns.values():
                conn.set_progress_handler(None, 0)
            shapes = {}
            for journey in answer["journeys"]:
                for leg in journey["legs"]:
                    mode = leg["mode"]
                    if mode not in shapes:
                        file = self.shape_dir / (mode + "-shapes.sqlite3")
                        shapes[mode] = self.shape_dir if not search_limits.shapes_stopped() and pin(file) else None
                    _add_names(conns[mode], {"legs": [leg], "evidence": result["evidence"][mode]}, shapes[mode])
            if self._source_signatures(sources) != tuple(sources.values()) or _digest(graph) != digest:
                raise Unavailable("Local sources changed. Search again with the updated indexes.")
            return answer

    def _walking_changes(self, payload, origin, destination, screening):
        """Retain exact platform identities before the secondary planner's caps."""
        from .multimodal import _snap_limit
        request = {"depart_at": payload["depart_at"], "allow_transfer": True,
                   "snap_screening": screening, "arrive_by": payload.get("arrive_by")}
        for side in ("origin", "destination"):
            request[side] = {k: v for k, v in payload[side].items() if k not in ("stop_id", "metro_stop_id")}
        limits = (_snap_limit(origin), _snap_limit(destination))
        extra = self._auto_point_bus(request, endpoint_limits=limits, selected_endpoints=(origin, destination))
        for journey in extra["journeys"]:
            for point, walk in ((origin, journey["walks"][0]), (destination, journey["walks"][-1])):
                if walk["type"] == "exact_indexed_stop" and ("metro_stop_id" in point or
                        "stop_id" in point and point["stop_id"] != walk["evidence"]["stop_id"]):
                    raise Unavailable("The selected bus stop could not be verified.")
        return extra

    def _auto_point_bus(self, payload, *, endpoint_limits=(30, 30), selected_endpoints=None):
        """Explicit schedule-only point planning; no model, live, save or watch."""
        from .walking import WalkingGraph
        from .point_bus_auto import plan, MAX_SCREEN_CANDIDATES, MAX_SNAP_PROBES, MAX_GRAPH_CALLS, MAX_PAIR_CHECKS
        from .walk_to_stops import _digest
        _fields(payload, {"origin", "destination", "depart_at"},
                {"arrive_by", "allow_transfer", "snap_screening", "stress"})
        allow_transfer = _boolean(payload, "allow_transfer", False)
        snap_screening = _boolean(payload, "snap_screening", False)
        stress_requested = _boolean(payload, "stress", False)

        origin, destination, depart, deadline = self._point_inputs(payload)
        def source_signature():
            # Automatic pins optional geometry only after merging results.
            return self._point_sources(include_shapes=selected_endpoints is None)

        before = source_signature()
        graph = WalkingGraph(self.walk_dir)
        graph_sha = _digest(graph)
        graph_provenance = _v7_graph_provenance(graph, graph_sha)

        def require_scope():
            if (source_signature() != before or _digest(graph) != graph_sha or
                    _v7_graph_provenance(graph, graph_sha) != graph_provenance):
                raise Unavailable("Local source changed; point journey discarded.")

        try:
            require_scope()
            try:
                conn = self._index("bus")
            except Unavailable:
                conn = None
            with (closing(conn) if conn is not None else nullcontext(None)):
                options = {"snap_screening": True} if snap_screening else {}
                if endpoint_limits != (30, 30):
                    options["endpoint_limits"] = endpoint_limits
                if selected_endpoints is not None:
                    options["selected_endpoints"] = selected_endpoints
                result = plan(conn, graph, origin, destination, depart, deadline,
                              allow_transfer=allow_transfer, **options)
                require_scope()
                # Core verifies stop identities, dated schedules, graph proof
                # and timing. Keep the HTTP-visible scope fixed to this request.
                if (not isinstance(result, dict) or result.get("status") not in
                        ("ok", "no_route", "partial_no_option", "unavailable", "invalid_request")
                        or result.get("origin") != origin or result.get("destination") != destination
                        or result.get("depart_at") != depart.isoformat()
                        or result.get("arrive_by") != (deadline.isoformat() if deadline else None)
                        or result.get("network") != "bus_only"
                        or result.get("allow_transfer") is not allow_transfer
                        or result.get("live_requested") is not False
                        or result.get("live_status") != "not_evaluated"
                        or result.get("live_evidence") != {"status": "not_evaluated", "legs": []}
                        or result.get("saved_profile") is not False):
                    raise Unavailable("Local point journey scope could not be verified.")
                coverage = result.get("coverage")
                if snap_screening:
                    # The screening mode is an explicit request. It cannot
                    # silently exceed the proven graph and pair budgets or
                    # substitute a snap observation for a path witness.
                    caps={"max_snap_screen_candidates_per_side":MAX_SCREEN_CANDIDATES,
                          "max_snap_probes":MAX_SNAP_PROBES,
                          "max_graph_calls":MAX_GRAPH_CALLS,"max_pair_checks":MAX_PAIR_CHECKS}
                    bounds={"graph_calls":MAX_GRAPH_CALLS,"graph_route_calls":MAX_GRAPH_CALLS,
                            "pair_checks":MAX_PAIR_CHECKS,"snap_probes":MAX_SNAP_PROBES,
                            "snap_cache_hits":192,"snap_screen_rejections":96}
                    if (not isinstance(coverage, dict) or coverage.get("snap_screening") is not True
                            or any(type(coverage.get(k)) is not int or coverage[k]!=n for k,n in caps.items())
                            or any(type(coverage.get(k)) is not int or not 0<=coverage[k]<=n for k,n in bounds.items())
                            or coverage["graph_calls"]!=coverage["graph_route_calls"]
                            or coverage["snap_probes"]+coverage["snap_cache_hits"]>192):
                        raise Unavailable("Local point screening budget could not be verified.")
                elif isinstance(coverage,dict) and "snap_screening" in coverage:
                    raise Unavailable("Unexpected point screening scope.")
                journeys = result.get("journeys")
                if (not isinstance(journeys, list) or len(journeys) > 3
                        or (result.get("status") == "ok") != bool(journeys)):
                    raise Unavailable("Local point journey options could not be verified.")
                meta = (_safe_metadata(dict(conn.execute("SELECT key,value FROM metadata")))
                        if conn is not None else {})
                ranks = []
                if journeys:
                    if conn is None or graph_sha is None or result.get("walk_graph_sha256") != graph_sha:
                        raise Unavailable("Local point journey source could not be verified.")
                    reported = result.get("evidence", {}).get("bus", {})
                    if any(reported.get(k) != meta.get(k) for k in ("mode", "feed_version", "sha256")):
                        raise Unavailable("Local bus journey source could not be verified.")
                    for j in journeys:
                        legs, walks = j.get("legs"), j.get("walks")
                        if (not isinstance(legs, list) or len(legs) not in (1, 2)
                                or len(legs) == 2 and not allow_transfer
                                or any(leg.get("mode") != "bus" for leg in legs)
                                or not isinstance(walks, list) or len(walks) != len(legs) + 1
                                or [w.get("kind") for w in walks] !=
                                (["access", "egress"] if len(legs) == 1 else ["access", "transfer", "egress"])
                                or j.get("live_status") != "not_evaluated"):
                            raise Unavailable("Local bus journey scope could not be verified.")
                        ranks.append(_verify_v7_point_journey(
                            conn, j, origin, destination, depart, deadline, allow_transfer, graph_provenance[0], meta,
                            endpoint_limits, automatic=selected_endpoints is not None))
                        if selected_endpoints is None:
                            for leg in legs:
                                _add_names(conn, {"legs": [leg], "evidence": meta}, self.shape_dir)
                        j["evidence"] = {"bus": meta}
                    preferred = next((i for i, rank in enumerate(ranks)
                                      if deadline is None or rank[0] <= deadline), None)
                    if (ranks != sorted(ranks) or len({rank[-1] for rank in ranks}) != len(ranks)
                            or type(result.get("selected")) is not int or result["selected"] != 0
                            or result.get("recommended_index") != preferred
                            or preferred is not None and type(result.get("recommended_index")) is not int):
                        raise Unavailable("Local option selection or deadline could not be verified.")
                elif result.get("selected") is not None or result.get("recommended_index") is not None:
                    raise Unavailable("Unexpected selection without a supported journey.")
                evidence = {"bus": meta} if result.get("evidence", {}).get("bus") else {}
                require_scope()
                if stress_requested:
                    from .point_decision_stress import compare_verified_points
                    report=compare_verified_points(result,ranks,deadline)
                    require_scope()
                    return {**result, "evidence": evidence,"schedule_stress":report}
                return {**result, "evidence": evidence}
        finally:
            close = getattr(graph, "close", None)
            if callable(close):
                close()

    def _save(self, payload):
        _fields(payload, {"name", "mode", "origin_id", "destination_id"},
                {"depart_time", "arrive_by", "max_transfers"})
        mode = _mode(payload["mode"])
        name = _text(payload["name"], "commute name", 100).strip()
        origin = _text(payload["origin_id"], "origin ID")
        destination = _text(payload["destination_id"], "destination ID")
        if origin == destination:
            raise BadRequest("Choose distinct origin and destination stop IDs.")
        max_transfers = payload.get("max_transfers", 1)
        if type(max_transfers) is not int or max_transfers not in (0, 1):
            raise BadRequest("Maximum transfers must be 0 or 1.")
        depart_time = _local_time(payload.get("depart_time"), "Departure preference")
        arrive_by = _local_time(payload.get("arrive_by"), "Arrival deadline")
        with closing(self._index(mode)) as conn:
            for sid in (origin, destination):
                if not conn.execute("SELECT 1 FROM stops WHERE stop_id=?", (sid,)).fetchone():
                    raise BadRequest("Unknown exact stop ID; select a result from stop search.")
        try:
            out = commutes.save_commute(self.memory_db, name, mode, origin, destination,
                                        depart_time, arrive_by, max_transfers)
        except ValueError:
            raise BadRequest("Invalid commute preference.") from None
        return {"status": "ok", "commute": self._named(out)}

    def _forget(self, payload):
        _fields(payload, {"name"})
        forgotten = commutes.forget_commute(self.memory_db, _text(payload["name"], "commute name", 100).strip())
        return {"status": "ok", "forgotten": forgotten}

    def _check(self, payload):
        _fields(payload, {"name"}, {"depart_at", "live", "remember"})
        saved = self._saved(payload["name"])
        depart = self._depart(payload, saved)
        deadline = _deadline(saved, depart)
        live_requested = _boolean(payload, "live")
        remember = _boolean(payload, "remember")
        return self._assess_plan(saved, depart, deadline, live_requested,
                                 remember=remember, saved_profile=True)

    def _plan(self, payload):
        """Transient exact-stop planning; never read or write commute memory."""
        _fields(payload, {"mode", "origin_id", "destination_id", "depart_at"},
                {"arrive_by", "max_transfers", "live"})
        mode = _mode(payload["mode"])
        origin = _text(payload["origin_id"], "origin ID")
        destination = _text(payload["destination_id"], "destination ID")
        if origin == destination:
            raise BadRequest("Choose distinct origin and destination stop IDs.")
        max_transfers = payload.get("max_transfers", 1)
        if type(max_transfers) is not int or max_transfers not in (0, 1):
            raise BadRequest("Maximum transfers must be 0 or 1.")
        depart = _instant(payload["depart_at"])
        v = payload.get("arrive_by")
        if v in (None, ""):
            deadline = None
        elif isinstance(v, str) and len(v) == 5:
            # HH:MM always means same day. Explicit dated ISO is required for
            # a next-day deadline, not silently rolled by the planner.
            deadline = datetime.combine(depart.date(), wall_time.fromisoformat(
                _local_time(v, "Arrival deadline")), routing.IST)
        else:
            deadline = _instant(v)
        transient = {"name": None, "mode": mode, "origin_id": origin,
                     "destination_id": destination, "max_transfers": max_transfers,
                     "depart_time": depart.strftime("%H:%M"),
                     "arrive_by": deadline.strftime("%H:%M") if deadline else None}
        return self._assess_plan(transient, depart, deadline, _boolean(payload, "live"),
                                 remember=False, saved_profile=False)

    def _multimodal(self, payload, *, live_guard=None):
        """Pilot point-to-point planning with mapped walk paths, never fabricated connections."""
        from .walking import WalkingGraph
        from .multimodal import plan_multimodal
        from .point_decisions import assess_point, static_leg_key
        _fields(payload, {"origin", "destination", "depart_at"}, {"arrive_by", "live", "network", "bus_transfers"})
        network=payload.get("network","bus_metro")
        if network not in ("bus_metro","bus_only"):
            raise BadRequest("Select Bus + Walk or Bus + Metro.")
        bus_only=network=="bus_only"
        bus_transfers=payload.get("bus_transfers",0)
        if type(bus_transfers) is not int or bus_transfers not in (0,1) or ("bus_transfers" in payload and not bus_only):
            raise BadRequest("Choose direct Bus + Walk or allow one same-stop bus transfer.")
        def coordinate(value):
            _fields(value, {"lat", "lon"}, {"name"})
            lat, lon = value["lat"], value["lon"]
            if not map_geometry.inside_bbox(lat, lon):
                raise BadRequest("Choose a point within the Hyderabad demonstration area.")
            name = _text(value.get("name", "Map point"), "point name", 160).strip()
            return {"lat":lat,"lon":lon,"name":name}
        origin, destination = coordinate(payload["origin"]), coordinate(payload["destination"])
        if (origin["lat"],origin["lon"]) == (destination["lat"],destination["lon"]):
            raise BadRequest("Choose distinct starting and destination points.")
        depart = _instant(payload["depart_at"])
        value = payload.get("arrive_by")
        if value in (None, ""):
            deadline = None
        elif isinstance(value,str) and len(value)==5:
            deadline = datetime.combine(depart.date(),wall_time.fromisoformat(_local_time(value,"Arrival deadline")),routing.IST)
        else:
            deadline = _instant(value)
        live_requested = _boolean(payload,"live")
        graph = None
        try:
            graph = WalkingGraph(graph_dir=self.walk_dir)
            if not graph.available:
                raise RuntimeError("Walking graph missing")
            graph_sha = graph.source_digest()
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            raise Unavailable("Local pedestrian network unavailable. Build the walking index first; no walking connection is guessed.") from None
        try:
            with closing(self._index("bus")) as bus, (nullcontext(None) if bus_only else closing(self._index("metro"))) as metro:
                conns = {"bus":bus} if bus_only else {"bus":bus,"metro":metro}
                metas = {mode:_safe_metadata(dict(conn.execute("SELECT key,value FROM metadata"))) for mode,conn in conns.items()}
                planned = plan_multimodal(bus, metro, graph, origin, destination, depart, arrive_by=deadline, limit=3, **({"bus_only":True,**({"bus_transfers":1} if bus_transfers else {})} if bus_only else {}))
                if not isinstance(planned,dict):
                    raise Unavailable("The multimodal pilot could not produce a supported journey.")
                journeys = planned.get("journeys",[])
                # Each transit leg is independently mapped and named from its own exact index.
                for journey in journeys:
                    for leg in journey.get("legs",[]):
                        mode = leg.get("mode")
                        if mode not in conns:
                            raise Unavailable("The multimodal pilot returned an unsupported transit mode.")
                        _add_names(conns[mode], {"legs":[leg],"evidence":metas[mode]}, self.shape_dir)
                checked = []
                if journeys and live_requested:
                    # One request-scoped cache: bound to three supported candidates
                    # with at most two indexed transit legs each. Every fixed source
                    # URL is fetched once by LiveEvidence and the shared throttle.
                    try:
                        engine = self._new_live(fetch_guard=live_guard) if live_guard is not None else self._new_live()
                    except Exception:
                        engine = None
                    for ci, candidate in enumerate(journeys[:3]):
                        for li,leg in enumerate(candidate.get("legs",[])[:2]):
                            mode = leg["mode"]
                            single = {"legs":[leg],"evidence":metas[mode],"transfers":0,
                                      "timing_basis":leg.get("timing_basis"),"route_validity":"static_network_supported"}
                            try:
                                if engine is None or (live_guard is not None and not live_guard()): raise ValueError("Evidence unavailable or watch ended")
                                safe = agent._safe_live(engine.check(mode,single,conns[mode]))
                                if not isinstance(safe,dict): raise ValueError("Invalid evidence")
                            except Exception:
                                safe = {"status":"unknown","reason":"This leg could not be checked against fresh live evidence."}
                            checked.append({"candidate_index":ci,"leg_index":li,"mode":mode,
                                            "route_id":leg.get("route_id"),"static_leg_key":static_leg_key(leg),"evidence":safe})
        finally:
            close = getattr(graph,"close",None)
            if callable(close): close()
        epoch = self._epoch()
        considered = {**planned,"journeys":journeys,"evidence":metas,"walk_graph_sha256":graph_sha,**({"network":"bus_only","bus_transfers":bus_transfers} if bus_only else {})}
        decision = assess_point(considered, checked,
                                arrive_by=deadline.isoformat() if deadline else None,
                                checked_at=epoch,live_requested=live_requested)
        preferred = decision.get("recommended_index")
        schedule_best = decision.get("inspection_index",decision.get("schedule_best_index"))
        selected = preferred if type(preferred) is int and 0 <= preferred < len(journeys) else (
            schedule_best if type(schedule_best) is int and 0 <= schedule_best < len(journeys) else (0 if journeys else None))
        selected_rows = [{k:v for k,v in row.items() if k not in ("candidate_index","static_leg_key")} for row in checked if row["candidate_index"] == selected]
        return {**considered,"selected":selected,"depart_at":depart.isoformat(),"arrive_by":deadline.isoformat() if deadline else None,
                "live_requested":live_requested,"live_evidence":{"status":"evaluated_per_leg" if selected_rows else "not_evaluated","legs":selected_rows},
                "candidate_evidence":[{k:v for k,v in row.items() if k!="static_leg_key"} for row in checked],"decision":decision,
                "saved_profile":False,"checked_at":self._now().isoformat(),"checked_at_epoch":epoch,"origin":origin,"destination":destination,**({"network":"bus_only","bus_transfers":bus_transfers} if bus_only else {})}


    def _validate_saved_access(self, origin, destination, access_points):
        """Verify selected exact public mapped nodes, never infer a landmark path.

        The user chooses the node. A fresh planner must still prove the directed
        access/egress walks; preserving an exact node is not an entrance claim.
        """
        from .walking import WalkingGraph, distance_m
        if not isinstance(access_points, dict) or set(access_points) - {"origin", "destination"}:
            raise BadRequest("Invalid mapped access preferences.")
        if not access_points:
            return
        points = {"origin": origin, "destination": destination}
        graph = WalkingGraph(self.walk_dir)
        if not graph.available:
            raise Unavailable("The local walking graph is unavailable. Reopen the saved points after restoring it.")
        try:
            graph.source_digest()
            with graph._open() as conn:
                for side, record in access_points.items():
                    _fields(record, {"landmark", "gap_m"})
                    point, landmark = points[side], record["landmark"]
                    _fields(point, {"lat", "lon"}, {"name"})
                    _fields(landmark, {"name", "kind", "lat", "lon", "coordinate_basis"})
                    name = _text(landmark["name"], "public landmark name", 160)
                    kind = _text(landmark["kind"], "public landmark type", 60)
                    basis = landmark["coordinate_basis"]
                    if (basis not in ("source_point", "representative_point")
                        or not map_geometry.inside_bbox(landmark["lat"], landmark["lon"])
                        or not map_geometry.inside_bbox(point["lat"], point["lon"])):
                        raise BadRequest("Mapped access requires an exact public landmark and eligible node.")
                    matches = places.search_places(name, 20)
                    exact = [m for m in matches if all(m.get(k) == landmark[k] for k in landmark)]
                    if len(exact) != 1:
                        raise BadRequest("The original public landmark could not be matched. Choose mapped access again.")
                    gap = distance_m((landmark["lat"], landmark["lon"]), (point["lat"], point["lon"]))
                    if type(record["gap_m"]) is not int or not 1 <= gap <= 800 or record["gap_m"] != round(gap):
                        raise BadRequest("Mapped access gap is invalid or exceeds 800 metres.")
                    node = graph._snap(conn, point["lat"], point["lon"], 0)
                    if (node is None or node[0] != 0 or (node[2], node[3]) != (point["lat"], point["lon"])):
                        raise BadRequest("The saved mapped point is no longer an eligible exact node. Choose mapped access again.")
        except (places.PlaceDataUnavailable, OSError, sqlite3.Error):
            raise Unavailable("Local public landmark or walking evidence could not be read.") from None
        finally:
            close = getattr(graph, "close", None)
            if callable(close): close()

    def _save_point_commute(self, payload):
        from . import point_commutes
        _fields(payload, {"name","origin","destination"}, {"depart_time","arrive_by","network","bus_transfers","access_points"})
        name = _text(payload["name"], "commute name", 100).strip()
        depart_time = _local_time(payload.get("depart_time"),"Departure preference")
        arrive_by = _local_time(payload.get("arrive_by"),"Arrival deadline")
        bus_scope = payload.get("network") == "bus_only"
        if not bus_scope and any(k in payload for k in ("network", "bus_transfers", "access_points")):
            raise BadRequest("Bus network preferences require explicit Bus + Walk scope.")
        extras = {}
        if bus_scope:
            transfers = payload.get("bus_transfers", 0)
            access = payload.get("access_points", {})
            if type(transfers) is not int or transfers not in (0,1):
                raise BadRequest("Allow at most one same-stop bus change.")
            for point in (payload["origin"], payload["destination"]):
                _fields(point, {"lat", "lon"}, {"name"})
                if not map_geometry.inside_bbox(point["lat"], point["lon"]):
                    raise BadRequest("Choose points in the Hyderabad demonstration area.")
            self._validate_saved_access(payload["origin"], payload["destination"], access)
            extras = {"network":"bus_only", "bus_transfers":transfers, "access_points":access}
        try:
            profile = point_commutes.save_point_commute(self.memory_db,name,payload["origin"],payload["destination"],depart_time,arrive_by,**extras)
        except ValueError:
            raise BadRequest("Invalid point commute preference.") from None
        self._watches.invalidate(profile["name"],profile["revision"])
        return {"status":"ok","commute":profile}

    def _point_profile(self, name):
        from . import point_commutes
        profile = point_commutes.get_point_commute(self.memory_db,_text(name,"point commute name",100).strip())
        if profile is None:
            raise BadRequest("Unknown saved point commute.")
        return profile

    def _check_point_commute(self, payload, *, live_guard=None):
        from . import point_commutes
        from .point_decisions import build_memory_summary, compare_memory
        _fields(payload,{"name"},{"depart_at","live","remember","revision"})
        profile = self._point_profile(payload["name"])
        depart = self._depart(payload,profile)
        deadline = _deadline(profile,depart)
        live_requested = _boolean(payload,"live")
        remember = _boolean(payload,"remember")
        if (remember or "revision" in payload) and payload.get("revision") != profile["revision"]:
            raise BadRequest("Saved point preferences changed; reopen the saved profile.")
        bus_scope = profile.get("network") == "bus_only"
        if bus_scope:
            self._validate_saved_access(profile["origin"], profile["destination"], profile["access_points"])
        before = point_commutes.history_point_observations(self.memory_db,profile["name"],limit=20)
        previous = before[0] if before else None
        # Saved coordinates and name stay local. Only explicit live checking
        # permits bounded fixed-source transit evidence requests.
        args = {"origin":profile["origin"],"destination":profile["destination"],
                "depart_at":depart.isoformat(),"arrive_by":deadline.isoformat() if deadline else None,
                "live":live_requested}
        if bus_scope:
            args.update(network="bus_only", bus_transfers=profile["bus_transfers"])
        def revision_guard():
            try:
                return ((live_guard is None or live_guard()) and
                        self._point_profile(profile["name"]) == profile)
            except (BadRequest, ValueError, OSError, sqlite3.Error):
                return False
        guard = revision_guard if bus_scope else live_guard
        if guard is not None and not guard():
            raise BadRequest("Saved point preferences changed; reopen the saved profile.")
        result = self._multimodal(args,live_guard=guard) if guard is not None else self._multimodal(args)
        if bus_scope and (not revision_guard() or result.get("network") != "bus_only" or result.get("bus_transfers") != profile["bus_transfers"]):
            raise BadRequest("Saved bus preferences or checked scope changed; reopen the saved profile.")
        epoch = result.get("checked_at_epoch",self._epoch())
        current = build_memory_summary(result,result["decision"],epoch,scope_key=hashlib.sha256(profile["revision"].encode()).hexdigest(), **({"allow_bus_scope":True} if bus_scope else {}))
        change = compare_memory(previous.get("summary") if previous else None,current)
        remembered = None
        if remember:
            remembered = point_commutes.record_point_observation(self.memory_db,profile["name"],current,epoch,
                                                                 expected_revision=profile.get("revision"))
        history = point_commutes.history_point_observations(self.memory_db,profile["name"],limit=20) if remember else before
        return {**result,"saved_profile":True,"point_commute":profile,
                "previous_observation":{**previous,"historical_only":True} if previous else None,
                "observation_change":change,"remember_result":remembered,"point_history":history}

    def _departure_advisor(self, payload):
        """Only explicit local comparisons for a revisioned saved Bus + Walk trip."""
        from .departure_advisor import compare
        _fields(payload, {"name", "revision", "depart_at"})
        profile = self._point_profile(payload["name"])
        if payload["revision"] != profile["revision"]:
            raise BadRequest("Saved point preferences changed; reopen the saved profile.")
        if profile.get("network") != "bus_only" or not profile.get("arrive_by"):
            raise BadRequest("Save a Bus + Walk commute with an arrival deadline first.")
        depart = _instant(payload["depart_at"])
        deadline = _deadline(profile, depart)
        if deadline is None or not depart < deadline <= depart+timedelta(hours=24):
            raise BadRequest("Choose a departure before the saved deadline, within one day.")
        self._validate_saved_access(profile["origin"],profile["destination"],profile["access_points"])
        paths=[self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3",self.shape_dir/"bus-shapes.sqlite3"]
        if profile["access_points"]:paths.append(Path(places.DATA_PATH))
        def signatures():
            stamps=[]
            for path in paths:
                try:
                    stat=path.stat()
                    stamps.append((stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns))
                except FileNotFoundError:stamps.append(None)
            return stamps
        source_files=signatures()
        def guard():
            try:
                if self._point_profile(profile["name"]) != profile or signatures()!=source_files:
                    return False
                self._validate_saved_access(profile["origin"],profile["destination"],profile["access_points"])
                return signatures()==source_files
            except (BadRequest,Unavailable,ValueError,OSError,sqlite3.Error):
                return False
        def planner(sample, fixed_deadline):
            # A fresh deterministic schedule search for the same selected points.
            # No provider/model, no history read or write, no route replacement.
            return self._multimodal({"origin":profile["origin"],"destination":profile["destination"],
                                     "depart_at":sample.isoformat(),"arrive_by":fixed_deadline.isoformat(),
                                     "network":"bus_only","bus_transfers":profile["bus_transfers"],"live":False})
        return compare(profile, depart, deadline, planner, guard)

    def _forget_point_commute(self, payload):
        from . import point_commutes
        _fields(payload,{"name","revision"})
        profile = self._point_profile(payload["name"])
        if payload["revision"] != profile["revision"]:
            raise BadRequest("Saved point preferences changed; reopen the saved profile.")
        forgotten = point_commutes.forget_point_commute(self.memory_db,profile["name"],expected_revision=profile["revision"])
        if not forgotten:
            raise BadRequest("Saved point preferences changed; reopen the saved profile.")
        self._watches.invalidate(profile["name"])
        return {"status":"ok","forgotten":forgotten}

    def _point_history(self, payload):
        from . import point_commutes
        _fields(payload,{"name"},{"limit"})
        name = self._point_profile(payload["name"])["name"]
        limit = payload.get("limit",10)
        if type(limit) is not int or not 1<=limit<=20:
            raise BadRequest("History limit must be between 1 and 20.")
        return {"status":"ok","history":point_commutes.history_point_observations(self.memory_db,name,limit=limit)}

    def _watch_start(self, payload):
        _fields(payload, {'name','revision'}, {'depart_at'})
        profile = self._point_profile(payload['name'])
        if payload['revision'] != profile['revision']:
            raise BadRequest('Saved point preferences changed; reopen the saved profile.')
        if profile.get('network') == 'bus_only':
            self._validate_saved_access(profile['origin'],profile['destination'],profile['access_points'])
        depart = self._depart(payload, profile)
        deadline = _deadline(profile, depart)
        now = self._epoch()
        if self._active_auto_watch():
            return {'status':'watch_busy','reason':'Another foreground watch is active. Stop it or wait for its short idle timeout.'}
        self._watches.next_attempt=max(self._watches.next_attempt,self._auto_watch.next_attempt())
        try:
            session = self._watches.start(profile, depart, deadline, now)
        except ValueError as exc:
            raise BadRequest(str(exc)) from None
        if session is None:
            return {'status':'watch_busy','reason':'Another foreground watch is active. Stop it in that tab or wait for its short idle timeout.'}
        return {'status':'ok','watch':self._watches.public(session,now)}

    def _watch_refresh(self, payload):
        from .point_decisions import build_memory_summary
        from .watch_policy import advance_watch, watch_signatures
        _fields(payload, {'id'})
        sid = _text(payload['id'],'watch session',80)
        session = self._watches.find(sid,self._epoch())
        ended = {'status':'watch_ended','reason':'This watch ended, expired, or was stopped. Start a new watch to check current evidence.'}
        if session is None:
            return ended
        def guard():
            if self._watches.find(sid,self._epoch()) is not session:
                return False
            try:
                profile = self._point_profile(session.name)
                return (profile['revision'] == session.revision
                        and profile.get('network','bus_metro') == session.network
                        and profile.get('bus_transfers', 0) == session.bus_transfers)
            except (BadRequest,ValueError,OSError,sqlite3.Error):
                return False
        if not guard():
            self._watches.stop(sid,self._epoch())
            return {'status':'watch_ended','reason':'Saved point preferences changed or cannot be read. Reopen the saved profile.'}
        now = self._epoch()
        if not self._watches.reserve(session,now):
            if self._watches.find(sid,now) is not session:
                return ended
            return {'status':'watch_wait','watch':self._watches.public(session,now),'reason':'Please wait for the next permitted refresh.'}
        result = None
        try:
            result = self._check_point_commute({'name':session.name,'revision':session.revision,'depart_at':session.depart_at,
                                                'live':True,'remember':False}, live_guard=guard)
        except Exception:
            result = None
        finally:
            self._watches.complete_attempt()
        now = self._epoch()
        if not guard():
            self._watches.stop(sid,now)
            return ended
        if not isinstance(result,dict) or not isinstance(result.get('decision'),dict):
            return {'status':'watch_retry','watch':self._watches.public(session,now),'result':None,'change':None,
                    'reason':'The local check could not be completed. Earlier information is not current.'}
        epoch = result.get('checked_at_epoch',now)
        try:
            summary = build_memory_summary(result,result['decision'],epoch,scope_key=hashlib.sha256(session.revision.encode()).hexdigest(), **({'allow_bus_scope':True} if session.network=='bus_only' else {}))
            advanced = advance_watch(session.state,summary,search_truncated=bool(result.get('coverage',{}).get('search_truncated',False)),
                                     checked_at=epoch,**watch_signatures(result,result['decision']))
            session.state = advanced['state']
        except (ValueError,TypeError,KeyError):
            return {'status':'watch_retry','watch':self._watches.public(session,now),'result':None,'change':None,
                    'reason':'The current evidence summary could not be verified. Earlier information is not current.'}
        return {'status':'ok','watch':self._watches.public(session,now),'result':result,'change':advanced['event']}

    def _watch_stop(self, payload):
        _fields(payload, {'id'})
        sid = _text(payload['id'],'watch session',80)
        if self._watches.stop(sid,self._epoch()):
            return {'status':'ok','stopped':True}
        return {'status':'watch_ended','reason':'This watch has already ended.','stopped':False}

    def _nearby(self, payload):
        from .walk_to_stops import MAX_SECONDS
        with search_limits.search(MAX_SECONDS):
            return self._nearby_results(payload)

    def _nearby_results(self, payload):
        _fields(payload, {"mode", "lat", "lon"}, {"limit", "include_walk"})
        mode = _mode(payload["mode"])
        include_walk = _boolean(payload, "include_walk")
        if include_walk and mode != "bus":
            raise BadRequest("Walking access for the departure board requires bus stops.")
        lat, lon = payload["lat"], payload["lon"]
        limit = payload.get("limit", 5)
        if not map_geometry.inside_bbox(lat, lon):
            raise BadRequest("Choose a pin inside the approximate Hyderabad demonstration area.")
        if type(limit) is not int or not 1 <= limit <= 10:
            raise BadRequest("Nearby stop limit must be between 1 and 10.")
        if include_walk:
            from .walking import WalkingGraph
            from .walk_to_stops import discover
            # Geographic candidates depend only on the bus index. A writer or
            # missing file on an optional sidecar must not hide those stops.
            def walk_signature():
                try:
                    return self._source_signatures([self.walk_dir / "walk.sqlite3"])[0]
                except (OSError, Unavailable):
                    return None

            bus = [self.index_dir / "bus.sqlite3"]
            before = self._source_signatures(bus)
            walk_before = walk_signature()
            graph = WalkingGraph(self.walk_dir) if walk_before else None
            with closing(self._index("bus")) as conn:
                result = discover(conn, graph, {"lat": lat, "lon": lon}, limit)
            if before != self._source_signatures(bus):
                raise Unavailable("The bus index changed during the search. Pick the point again.")
            if result["candidates"] and walk_before != walk_signature():
                for stop in result["candidates"]:
                    stop.pop("walk", None)
                result["walking_status"] = "unavailable"
            return result
        with closing(self._index(mode)) as conn:
            candidates = map_geometry.nearby_stops(conn, lat, lon, limit)
        return {"status": "ok", "mode": mode, "lat": lat, "lon": lon,
                "candidates": candidates, "note": map_geometry.NEARBY_NOTE}

    def _nearby_walk(self,payload):
        """Read-only local mapped access from an explicit point to indexed bus stops."""
        from .walking import WalkingGraph
        from .walk_to_stops import find
        _fields(payload,{"lat","lon"},{"limit"})
        lat,lon=payload["lat"],payload["lon"]
        limit=payload.get("limit",5)
        if not map_geometry.inside_bbox(lat,lon) or type(limit) is not int or not 1<=limit<=5:
            raise BadRequest("Choose a point in the Hyderabad demonstration area and up to five mapped stops.")
        point={"lat":lat,"lon":lon}
        graph=WalkingGraph(self.walk_dir)
        def signature():
            result=[]
            for p in (self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3"):
                try:
                    st=p.stat();result.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:result.append(None)
            return result
        try:
            if not graph.available:
                return find(None,graph,point,limit=limit)
            before=signature()
            with closing(self._index("bus")) as conn:
                result=find(conn,graph,point,limit=limit)
            if signature()!=before:
                return {**result,"status":"unavailable","candidates":[],"coverage":{**result["coverage"],"search_truncated":True}}
            return result
        finally:
            close=getattr(graph,"close",None)
            if callable(close):close()

    def _bus_walk_transfer(self,payload):
        from .walking import WalkingGraph
        from .walking_bus_transfer import plan
        keys=('origin_id','transfer_from_id','transfer_to_id','destination_id')
        _fields(payload, {*keys,'depart_at'}, {'arrive_by'})
        ids=tuple(_text(payload[k],k) for k in keys)
        if len(set(ids))!=4:raise BadRequest("Choose four distinct exact bus stops.")
        depart=_instant(payload['depart_at'])
        by=payload.get('arrive_by')
        if by is None or by=='':deadline=None
        elif isinstance(by,str) and len(by)==5:
            deadline=datetime.combine(depart.date(),wall_time.fromisoformat(_local_time(by,'Arrival deadline')),routing.IST)
        else:deadline=_instant(by)
        if deadline is not None and not timedelta(0)<deadline-depart<=timedelta(hours=24):
            raise BadRequest("Arrival deadline must be later and within one day.")
        def signature():
            result=[]
            for path in (self.index_dir/'bus.sqlite3',self.walk_dir/'walk.sqlite3',self.shape_dir/'bus-shapes.sqlite3'):
                try:
                    st=path.stat();result.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:result.append(None)
            return result
        before=signature()
        graph=WalkingGraph(self.walk_dir)
        try:
            if not graph.available:return plan(None,graph,*ids,depart,deadline)
            with closing(self._index('bus')) as conn:
                result=plan(conn,graph,*ids,depart,deadline)
                for j in result.get('journeys',[]):_add_names(conn,j,self.shape_dir)
                result['evidence']=_safe_metadata(result.get('evidence',{}))
            if signature()!=before:
                return {**result,'status':'unavailable','journeys':[],'selected':None,'recommended_index':None,'reason':'Local source changed; result discarded.'}
            return result
        finally:
            close=getattr(graph,'close',None)
            if callable(close):close()

    def _auto_bus_walk_transfer(self,payload):
        from .walking import WalkingGraph
        from .auto_walking_transfer import plan
        keys=('origin_id','destination_id')
        _fields(payload, {*keys,'depart_at'}, {'arrive_by'})
        ids=tuple(_text(payload[k],k) for k in keys)
        if len(set(ids))!=2:raise BadRequest("Choose two distinct exact bus stops.")
        depart=_auto_instant(payload['depart_at'])
        by=payload.get('arrive_by')
        if by is None or by=='':deadline=None
        elif isinstance(by,str) and len(by)==5:
            deadline=datetime.combine(depart.date(),wall_time.fromisoformat(_local_time(by,'Arrival deadline')),routing.IST)
        else:deadline=_auto_instant(by)
        if deadline is not None and not timedelta(0)<deadline-depart<=timedelta(hours=24):
            raise BadRequest("Arrival deadline must be later and within one day.")
        def signature():
            result=[]
            for path in (self.index_dir/'bus.sqlite3',self.walk_dir/'walk.sqlite3',self.shape_dir/'bus-shapes.sqlite3'):
                try:
                    st=path.stat();result.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:result.append(None)
            return result
        before=signature()
        graph=WalkingGraph(self.walk_dir)
        try:
            with closing(self._index('bus')) as conn:
                result=plan(conn,graph,*ids,depart,deadline)
                for j in result.get('journeys',[]):_add_names(conn,j,self.shape_dir)
                result['evidence']=_safe_metadata(result.get('evidence',{}))
            if signature()!=before:
                return {**result,'status':'unavailable','journeys':[],'selected':None,'recommended_index':None,'reason':'Local source changed; result discarded.'}
            return result
        finally:
            close=getattr(graph,'close',None)
            if callable(close):close()

    def _auto_bus_decision(self,payload):
        _fields(payload,{"origin_id","destination_id","depart_at","live"},{"arrive_by","stress"})
        live=_boolean(payload,"live");stress_requested=_boolean(payload,"stress",False)
        if live and stress_requested:raise BadRequest("Hypothetical stress comparison is schedule-only.")
        return self._auto_decision_check({k:v for k,v in payload.items() if k not in ("live","stress")},live,
                    **({"include_stress":True} if stress_requested else {}))

    def _auto_decision_check(self,payload,live,*,scope_guard=None,include_freshness=False,include_stress=False):
        """Recompute locally, then explicitly check only supported exact legs."""
        from .walking import WalkingGraph
        from .walk_to_stops import _digest,verify_directed_path
        from .bus_walk_transfer_policy import get_stop,validate_leg,transfer_rule,transfer_timing
        from .auto_walking_transfer import plan
        from .auto_transfer_decisions import assess
        from .point_decisions import static_leg_key
        _fields(payload,{"origin_id","destination_id","depart_at"},{"arrive_by"})
        origin=_text(payload["origin_id"],"origin bus stop ID")
        dest=_text(payload["destination_id"],"destination bus stop ID")
        if origin==dest:raise BadRequest("Choose two distinct exact bus stops.")
        depart=_auto_instant(payload["depart_at"])
        by=payload.get("arrive_by")
        if by in (None,""):deadline=None
        elif isinstance(by,str) and len(by)==5:
            deadline=datetime.combine(depart.date(),wall_time.fromisoformat(_local_time(by,"Arrival deadline")),routing.IST)
        else:deadline=_auto_instant(by)
        if deadline is not None and not timedelta(0)<deadline-depart<=timedelta(hours=24):
            raise BadRequest("Arrival deadline must be later and within one day.")
        now=self._now()
        if live and (depart.date()!=now.date() or not -60<=(depart-now).total_seconds()<=7200):
            raise BadRequest("Live evidence is for today's departure from now to two hours ahead only. Choose schedule-only for other times.")
        def signature():
            items=[]
            for path in (self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3",self.shape_dir/"bus-shapes.sqlite3"):
                try:
                    st=path.stat();items.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:items.append(None)
            return items
        before=signature()
        stress_before=self._auto_watch_source_signature() if include_stress else None
        graph=WalkingGraph(self.walk_dir)
        graph_sha=_digest(graph)
        # A failed guard is latched for the rest of this explicit check.
        # Each upstream fetch revalidates the original request scope, rather
        # than merely dropping a stale result after both sources were fetched.
        invalidated=None
        def require_scope():
            nonlocal invalidated
            if invalidated is None:
                try:
                    if scope_guard is not None and scope_guard() is not True:
                        invalidated=BadRequest("Saved commute changed during the check; result discarded.")
                    elif (signature()!=before or _digest(graph)!=graph_sha
                          or include_stress and self._auto_watch_source_signature()!=stress_before):
                        invalidated=Unavailable("Local source changed; comparison discarded.")
                    elif live:
                        current=self._now()
                        if depart.date()!=current.date() or not -60<=(depart-current).total_seconds()<=7200:
                            invalidated=BadRequest("The current live-check window ended. Choose a new departure.")
                except Exception:
                    invalidated=Unavailable("Local comparison scope could not be revalidated; result discarded.")
            if invalidated is not None:raise invalidated
        def fetch_guard():
            try:
                require_scope()
                return True
            except (BadRequest,Unavailable):
                return False
        try:
            require_scope()
            with closing(self._index("bus")) as conn:
                planned=plan(conn,graph,origin,dest,depart,deadline)
                if not isinstance(planned,dict):raise Unavailable("Automatic schedule comparison unavailable.")
                require_scope()
                if planned.get("status") in ("invalid_request","unavailable"):
                    result={**planned,"evidence":_safe_metadata(planned.get("evidence",{}))}
                    if include_stress:
                        from .decision_stress import compare
                        result["schedule_stress"]=compare(planned)
                        require_scope()
                    return result
                journeys=planned.get("journeys",[])
                if not isinstance(journeys,list) or len(journeys)>3:raise Unavailable("Automatic schedule comparison unavailable.")
                planned["walk_graph_sha256"]=graph_sha
                planned["evidence"]=_safe_metadata(planned.get("evidence",{}))
                checked=[]
                # Establish valid static candidates before requesting any external evidence.
                static=assess(planned,[],self._epoch(),False)
                valid={v["index"] for v in static.get("candidate_assessments",[]) if type(v.get("index")) is int}
                meta=dict(conn.execute("SELECT key,value FROM metadata"))
                if (static.get("state")=="invalid_static_scope" or len(valid)!=len(journeys)
                    or planned.get("depart_at")!=depart.isoformat()
                    or planned.get("arrive_by")!=(deadline.isoformat() if deadline else None)
                    or any(planned["evidence"].get(k)!=meta.get(k) for k in ("mode","feed_version","sha256"))):
                    raise Unavailable("Local candidate scope could not be verified; result discarded.")
                for candidate in journeys:
                    legs=candidate["legs"]
                    if legs[0]["from_stop_id"]!=origin or legs[-1]["to_stop_id"]!=dest:
                        raise Unavailable("Local candidate endpoints changed; result discarded.")
                    first=validate_leg(conn,legs[0],origin,legs[0]["to_stop_id"],depart)
                    if first is None:raise Unavailable("Local dated bus leg could not be verified.")
                    if len(legs)==2:
                        a=get_stop(conn,legs[0]["to_stop_id"]);b=get_stop(conn,legs[1]["from_stop_id"])
                        rule=transfer_rule(conn,a,b)
                        second=validate_leg(conn,legs[1],legs[1]["from_stop_id"],dest,first[1])
                        walk=candidate["walks"][0]
                        timing=transfer_timing(walk,rule,first[1],second[0],stops=(a,b)) if second else None
                        if a is None or b is None or timing is None or any(candidate["transfer"].get(k)!=v for k,v in timing.items()) or verify_directed_path(graph,walk,a,b,graph_sha) is not True:
                            raise Unavailable("Local walking change could not be independently verified.")
                require_scope()
                if live and valid:
                    try:engine=self._new_live(fetch_guard=fetch_guard)
                    except Exception:engine=None
                    for ci,candidate in enumerate(journeys):
                        if ci not in valid:continue
                        for li,leg in enumerate(candidate.get("legs",[])[:2]):
                            require_scope()
                            try:
                                if engine is None:raise ValueError("Evidence unavailable")
                                single={"legs":[leg],"evidence":planned["evidence"],"transfers":0,"timing_basis":leg.get("timing_basis"),"route_validity":"static_network_supported"}
                                safe=agent._safe_live(engine.check("bus",single,conn,**({"include_freshness":True} if include_freshness else {})))
                                if not isinstance(safe,dict):raise ValueError("Invalid evidence")
                            except Exception:
                                safe={"status":"unknown"}
                            require_scope()
                            checked.append({"candidate_index":ci,"leg_index":li,"mode":"bus","route_id":leg["route_id"],"static_leg_key":static_leg_key(leg),"evidence":safe})
                require_scope()
                epoch=self._epoch()
                decision=assess(planned,checked,epoch,live,**({"include_freshness":True} if include_freshness else {}))
                for j in journeys:_add_names(conn,j,self.shape_dir)
                require_scope()
                result={**planned,"selected":decision.get("inspection_index"),"recommended_index":decision.get("recommended_index"),"decision":decision,"live_requested":live,"checked_at":epoch}
                if include_stress:
                    from .decision_stress import compare
                    result["schedule_stress"]=compare(planned)
                    require_scope()
                return result
        finally:
            close=getattr(graph,"close",None)
            if callable(close):close()

    def _named_auto(self,profile):
        if profile is None:return None
        with closing(self._index("bus")) as conn:
            from .bus_walk_transfer_policy import get_stop
            src=get_stop(conn,profile["origin_id"]);dst=get_stop(conn,profile["destination_id"])
        return {**profile,"origin_name":src["name"] if src else "Unavailable indexed stop","destination_name":dst["name"] if dst else "Unavailable indexed stop"}

    def _save_auto_commute(self,payload):
        from . import auto_commutes
        from .bus_walk_transfer_policy import get_stop
        _fields(payload,{"name","origin_id","destination_id","depart_time"},{"arrive_by","expected_revision"})
        origin=_text(payload["origin_id"],"origin bus stop ID");dest=_text(payload["destination_id"],"destination bus stop ID")
        if origin==dest:raise BadRequest("Choose two distinct exact bus stops.")
        with closing(self._index("bus")) as conn:
            if not get_stop(conn,origin) or not get_stop(conn,dest):raise BadRequest("Choose existing exact indexed bus stops.")
        name=_text(payload["name"],"commute name",100).strip()
        depart=_local_time(payload["depart_time"],"Departure time")
        if depart is None:raise BadRequest("Departure time is required.")
        by=_local_time(payload.get("arrive_by"),"Arrival deadline")
        revision=payload.get("expected_revision")
        if revision is not None:revision=_text(revision,"profile revision",32)
        try:
            saved=auto_commutes.save(self.memory_db,name,origin,dest,depart,by,expected_revision=revision)
        except ValueError:raise BadRequest("Invalid or changed commute preferences. Refresh saved profiles.") from None
        if revision is not None and revision!=saved["revision"]:
            self._auto_watch.invalidate(revision)
        return {"status":"ok","profile":self._named_auto(saved)}

    def _list_auto_commutes(self,payload):
        from . import auto_commutes
        _fields(payload,set())
        profiles=auto_commutes.list_profiles(self.memory_db)
        return {"status":"ok","profiles":[self._named_auto(p) for p in profiles]}

    def _auto_profile(self,payload,optional=()):
        from . import auto_commutes
        _fields(payload,{"name","revision"},optional)
        name=_text(payload["name"],"commute name",100).strip()
        revision=_text(payload["revision"],"profile revision",32)
        saved=auto_commutes.get(self.memory_db,name)
        if saved is None or saved["revision"]!=revision:raise BadRequest("Saved commute changed or was removed. Refresh profiles.")
        return saved

    def _check_auto_commute(self,payload,*,include_freshness=False,outer_scope_guard=None):
        from . import auto_commutes
        from .auto_transfer_decisions import summary
        saved=self._auto_profile(payload,{"depart_at","live","remember","stress"})
        live=_boolean(payload,"live");remember=_boolean(payload,"remember")
        stress_requested=_boolean(payload,"stress",False)
        if stress_requested and (live or remember):
            raise BadRequest("Hypothetical stress comparison is schedule-only and read-only.")
        # Pin the request's exact saved preference/source scope across the
        # final named-profile projection, which opens the local bus index
        # after the inner planner and stress comparison have returned.
        stress_source=self._auto_watch_source_signature() if stress_requested else None
        depart=_auto_instant(payload["depart_at"]) if "depart_at" in payload else datetime.combine(self._now().date(),wall_time.fromisoformat(saved["depart_time"]),routing.IST)
        deadline=_deadline(saved,depart)
        if deadline is not None and deadline<=depart:raise BadRequest("The departure is at or after the saved arrival deadline.")
        request={"origin_id":saved["origin_id"],"destination_id":saved["destination_id"],"depart_at":depart.isoformat()}
        if deadline is not None:request["arrive_by"]=deadline.isoformat()
        def still_current():
            current=auto_commutes.get(self.memory_db,saved["name"])
            return (current is not None and current["revision"]==saved["revision"]
                    and (not stress_requested or (current==saved and
                         self._auto_watch_source_signature()==stress_source))
                    and (outer_scope_guard is None or outer_scope_guard() is True))
        out=self._auto_decision_check(request,live,scope_guard=still_current,**({"include_freshness":True} if include_freshness else {}),
                                      **({"include_stress":True} if stress_requested else {}))
        latest=auto_commutes.get(self.memory_db,saved["name"])
        if latest is None or latest["revision"]!=saved["revision"]:raise BadRequest("Saved commute changed during the check; result discarded.")
        memory_change=None
        if remember and out.get("decision") is not None:
            derived=summary(out,out["decision"],out["checked_at"])
            if derived is not None:
                derived["scope_key"]=auto_commutes.scope_key(saved["revision"],derived["depart_at"],derived["arrive_by"])
                try:memory_change=auto_commutes.record(self.memory_db,saved["name"],saved["revision"],derived)
                except ValueError:raise BadRequest("Saved commute changed or check could not be remembered.") from None
            else:memory_change={"changed":False,"comparable":False,"note":"No valid scoped summary to remember."}
        if stress_requested and not still_current():
            raise Unavailable("Saved commute or local source changed; result discarded.")
        named=self._named_auto(saved)
        if stress_requested and not still_current():
            raise Unavailable("Saved commute or local source changed; result discarded.")
        return {**out,"profile":named,"memory_change":memory_change,"remember_requested":remember}

    def _auto_commute_agent(self,payload):
        """Explicit read-only retrieval over one saved automatic revision."""
        from . import auto_commutes, commute_agent
        from .bus_walk_transfer_policy import get_stop
        _fields(payload,{"name","revision"},{"focus","depart_at","live","use_model"})
        focus=payload.get("focus","overview")
        if not isinstance(focus,str) or focus not in ("overview","changes","history"):
            raise BadRequest("Choose overview, changes or history.")
        live=_boolean(payload,"live")
        use_model=_boolean(payload,"use_model")
        name=_text(payload["name"],"commute name",100)
        if name!=name.strip():raise BadRequest("Choose an exact saved commute name.")
        revision=_text(payload["revision"],"profile revision",32)
        if re.fullmatch(r"[0-9a-f]{32}",revision) is None:
            raise BadRequest("Choose the current saved commute revision.")
        saved=self._auto_profile({"name":name,"revision":revision})
        now=self._now()
        explicit=_auto_instant(payload["depart_at"]) if "depart_at" in payload else None
        depart=explicit if explicit is not None else datetime.combine(
            now.date(),wall_time.fromisoformat(saved["depart_time"]),routing.IST)
        deadline=_deadline(saved,depart)
        if deadline is not None and not timedelta(0)<deadline-depart<=timedelta(hours=24):
            raise BadRequest("The departure must precede the saved arrival deadline within one day.")
        source_paths=() if focus=="history" else (
            self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3",self.shape_dir/"bus-shapes.sqlite3")
        def source_signature():
            out=[]
            for path in source_paths:
                # A live SQLite write journal/WAL makes the source unpinnable.
                # Read-only normal DELETE-journal databases create neither.
                if any(path.with_name(path.name+suffix).exists() for suffix in ("-journal","-wal")):
                    raise Unavailable("A local source has an active write journal; retry after it closes.")
                try:
                    st=path.stat();out.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:out.append(None)
            return tuple(out)
        source_before=source_signature()
        if focus!="history":
            if live and (depart.date()!=now.date() or not -60<=(depart-now).total_seconds()<=7200):
                raise BadRequest("Live evidence is for today's departure from now to two hours ahead only. Choose schedule-only for other times.")
            # Verify both saved endpoints before invoking any paid optional model.
            with closing(self._index("bus")) as conn:
                if not get_stop(conn,saved["origin_id"]) or not get_stop(conn,saved["destination_id"]):
                    raise BadRequest("A saved stop is no longer in the current bus schedule index.")

        def require_scope(n,r):
            if n!=name or r!=revision:
                raise BadRequest("Saved commute scope changed.")
            current=auto_commutes.get(self.memory_db,name)
            if current!=saved or source_signature()!=source_before:
                raise BadRequest("Saved commute or local source changed. Refresh profiles.")
            return current
        def get_decision(n,r,dated,requested_live):
            require_scope(n,r)
            if (focus=="history" or dated!=depart.isoformat() or type(requested_live) is not bool
                    or (requested_live and not live)):
                raise BadRequest("The current check is outside its authorized scope.")
            result=self._check_auto_commute({"name":name,"revision":revision,
                "depart_at":dated,"live":requested_live,"remember":False},include_freshness=True,
                outer_scope_guard=lambda: require_scope(n,r)==saved)
            require_scope(n,r)
            return result
        def get_history(n,r):
            require_scope(n,r)
            rows=auto_commutes.history_with_discarded(self.memory_db,name,revision)
            require_scope(n,r)
            return rows

        model_factory=None
        if use_model:
            if self.model_factory is not None:model_factory=self.model_factory
            elif self._configured():model_factory=GeminiModel
        return commute_agent.run_commute_agent(name=name,revision=revision,
            get_profile=require_scope,get_decision=get_decision,get_history=get_history,
            clock=self._now,depart_at=explicit.isoformat() if explicit is not None else None,
            live=live,use_model=use_model,model_factory=model_factory,focus=focus)

    def _auto_departure_advisor(self,payload):
        """Compare three dated schedule samples for one saved exact-stop revision."""
        from . import auto_commutes, auto_departure_advisor
        _fields(payload,{"name","revision"},{"depart_at","arrive_by"})
        name=_text(payload["name"],"commute name",100)
        if name!=name.strip():raise BadRequest("Choose an exact saved commute name.")
        revision=_text(payload["revision"],"profile revision",32)
        if re.fullmatch(r"[0-9a-f]{32}",revision) is None:
            raise BadRequest("Choose the current saved commute revision.")
        saved=self._auto_profile({"name":name,"revision":revision})
        if not saved.get("arrive_by"):
            raise BadRequest("Save an arrival deadline before comparing departures.")
        depart=_auto_instant(payload["depart_at"]) if "depart_at" in payload else datetime.combine(
            self._now().date(),wall_time.fromisoformat(saved["depart_time"]),routing.IST)
        # Compute a relative saved deadline once; every sampled departure must
        # use this same absolute deadline even when a sample crosses midnight.
        fixed=_deadline(saved,depart)
        if "arrive_by" in payload:
            by=payload["arrive_by"]
            if isinstance(by,str) and len(by)==5:
                if _local_time(by,"Arrival deadline")!=saved["arrive_by"]:
                    raise BadRequest("Use the arrival deadline saved in this commute.")
            else:
                fixed=_auto_instant(by)
        if (fixed is None or fixed.strftime("%H:%M")!=saved["arrive_by"]
                or fixed.second or fixed.microsecond
                or not timedelta(0)<fixed-depart<=timedelta(hours=24)):
            raise BadRequest("Choose the saved arrival time on an exact later date within one day.")
        source_paths=(self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3",self.shape_dir/"bus-shapes.sqlite3")
        def source_signature():
            stamps=[]
            for path in source_paths:
                if any(path.with_name(path.name+suffix).exists() for suffix in ("-journal","-wal")):
                    raise Unavailable("A local source has an active write journal; retry after it closes.")
                try:
                    st=path.stat()
                    stamps.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
                except FileNotFoundError:stamps.append(None)
            return tuple(stamps)
        source_before=source_signature()
        invalidated=False
        def guard():
            nonlocal invalidated
            if not invalidated:
                try:
                    invalidated=(auto_commutes.get(self.memory_db,name)!=saved or source_signature()!=source_before)
                except Exception:invalidated=True
            return not invalidated
        def planner(sample,absolute_deadline):
            if not guard() or absolute_deadline!=fixed:
                raise BadRequest("Saved commute or local sources changed during comparison.")
            return self._auto_decision_check({"origin_id":saved["origin_id"],
                "destination_id":saved["destination_id"],"depart_at":sample.isoformat(),
                "arrive_by":absolute_deadline.isoformat()},False,scope_guard=guard)
        result=auto_departure_advisor.compare(saved,depart,fixed,planner,guard)
        if not guard():
            return {**result,"status":"scope_changed","slots":[],"latest_sampled_fit_index":None,
                    "coverage_partial":True,"source_scope":None}
        for row in result.get("slots",[]):
            if row.get("status")=="fits_schedule":
                sample=_auto_instant(row["depart_at"])
                row["can_apply_departure"]=_deadline(saved,sample)==fixed
                if not row["can_apply_departure"]:
                    row["apply_reason"]="The saved check would reconstruct a different arrival date. This sample is display-only."
        return result

    def _auto_watch_source_signature(self):
        result=[]
        for path in (self.index_dir/"bus.sqlite3",self.walk_dir/"walk.sqlite3",self.shape_dir/"bus-shapes.sqlite3"):
            if any(path.with_name(path.name+suffix).exists() for suffix in ("-journal","-wal")):
                raise Unavailable("A local source has an active write journal; retry after it closes.")
            try:
                st=path.stat();result.append((st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns))
            except FileNotFoundError:result.append(None)
        return tuple(result)

    def _active_auto_watch(self):
        context=self._auto_watch_context
        if context is None:return False
        result=self._auto_watch.status(context["id"],guard=context["guard"])
        if result["status"] in ("active","checking"):return True
        self._auto_watch_context=None
        return False

    def _auto_watch_start(self,payload):
        """Start a bounded foreground exact-stop watch without any live fetch."""
        from . import auto_commutes
        from .bus_walk_transfer_policy import get_stop
        _fields(payload,{"name","revision","live"},{"depart_at"})
        if payload["live"] is not True:raise BadRequest("Explicit live watch consent is required.")
        saved=self._auto_profile(payload,{"depart_at","live"})
        now=self._now()
        depart=_auto_instant(payload["depart_at"]) if "depart_at" in payload else datetime.combine(
            now.date(),wall_time.fromisoformat(saved["depart_time"]),routing.IST)
        if depart.date()!=now.date() or not 0<(depart-now).total_seconds()<=7200:
            raise BadRequest("Choose today's future departure within two hours.")
        deadline=_deadline(saved,depart)
        if deadline is not None and not timedelta(0)<deadline-depart<=timedelta(hours=24):
            raise BadRequest("The departure must precede the saved arrival deadline.")
        if self._watches.current(self._epoch()) is not None or self._active_auto_watch():
            return {"status":"watch_busy"}
        signature=self._auto_watch_source_signature()
        with closing(self._index("bus")) as conn:
            if not get_stop(conn,saved["origin_id"]) or not get_stop(conn,saved["destination_id"]):
                raise BadRequest("A saved stop is no longer in the current bus schedule index.")
        token={}
        def guard():
            current=self._now()
            return (depart.date()==current.date() and 0<(depart-current).total_seconds()<=7200
                    and auto_commutes.get(self.memory_db,saved["name"])==saved
                    and self._auto_watch_source_signature()==signature
                    and ("id" not in token or self._auto_watch.scope_active(token["id"])))
        self._auto_watch.defer_until(self._watches.next_attempt)
        result=self._auto_watch.start(saved["revision"],depart,deadline,guard=guard)
        if result.get("status")=="active":
            token["id"]=result["session_id"]
            self._auto_watch_context={"id":token["id"],"saved":saved,"depart":depart,"deadline":deadline,"guard":guard}
        return result

    def _auto_watch_context_for(self,payload):
        _fields(payload,{"session_id"})
        token=_text(payload["session_id"],"watch session",80)
        ctx=self._auto_watch_context
        return token,ctx if ctx is not None and ctx["id"]==token else None

    def _auto_watch_refresh(self,payload):
        from . import commute_agent
        token,ctx=self._auto_watch_context_for(payload)
        if ctx is None:return {"status":"inactive"}
        saved,depart,deadline,guard=(ctx[k] for k in ("saved","depart","deadline","guard"))
        def recompute():
            out=self._check_auto_commute({"name":saved["name"],"revision":saved["revision"],
                "depart_at":depart.isoformat(),"live":True,"remember":False},
                include_freshness=True,outer_scope_guard=guard)
            summary=commute_agent._validated_decision(out,saved,depart,deadline,True,self._now())
            if summary is None:return None
            positive=summary["state"] in ("route_observed","provider_trip_evidence","alternative_recommended",
                         "confirmed_disruption_no_feasible_alternative") or summary["disrupted_candidates"]>0
            stamps=commute_agent._live_timestamps(out)
            # Revalidate all contributing exact leg/check/entity ages; a
            # fresh header alone is not a proof of an exact disruption.
            if stamps is None or any(type(t) is not int or not -30<=self._epoch()-t<=90 for t in stamps):
                return None
            return {"summary":summary,"minimum_evidence_timestamp":min(stamps) if positive and stamps else None}
        result=self._auto_watch.tick(token,guard=guard,recompute=recompute)
        self._watches.next_attempt=max(self._watches.next_attempt,self._auto_watch.next_attempt())
        if result["status"] in ("inactive","scope_changed"):self._auto_watch_context=None
        return result

    def _auto_watch_status(self,payload):
        token,ctx=self._auto_watch_context_for(payload)
        if ctx is None:return {"status":"inactive"}
        result=self._auto_watch.status(token,guard=ctx["guard"])
        if result["status"] in ("inactive","scope_changed"):self._auto_watch_context=None
        return result

    def _auto_watch_stop(self,payload):
        token,ctx=self._auto_watch_context_for(payload)
        if ctx is None:return {"status":"inactive"}
        result=self._auto_watch.stop(token)
        self._auto_watch_context=None
        return result

    def _auto_commute_history(self,payload):
        from . import auto_commutes
        saved=self._auto_profile(payload)
        return {"status":"ok","profile":self._named_auto(saved),"history":auto_commutes.history(self.memory_db,saved["name"],saved["revision"])}

    def _forget_auto_commute(self,payload):
        from . import auto_commutes
        saved=self._auto_profile(payload)
        forgotten=auto_commutes.forget(self.memory_db,saved["name"],expected_revision=saved["revision"])
        if forgotten:self._auto_watch.invalidate(saved["revision"])
        return {"status":"ok","forgotten":forgotten}

    def _access_points(self,payload):
        from .walking import WalkingGraph
        from .access_points import suggest_access_points, MAX_STOP_SCREEN_CANDIDATES, MAX_PATH_CHECKS, MAX_STOP_SNAP_CHECKS, MAX_CANDIDATE_CHECKS
        _fields(payload,{"landmark","side"},{"radius_m","limit","eligible_screening"})
        eligible_screening=_boolean(payload,"eligible_screening",False)
        landmark=payload["landmark"]
        _fields(landmark,{"name","kind","lat","lon","coordinate_basis"})
        name=_text(landmark["name"],"public landmark name",160)
        kind=_text(landmark["kind"],"public landmark type",60)
        basis=landmark["coordinate_basis"]
        if basis not in ("source_point","representative_point") or not map_geometry.inside_bbox(landmark["lat"],landmark["lon"]):
            raise BadRequest("Choose an exact public named place from the local gazetteer.")
        side=payload["side"]
        radius=payload.get("radius_m",400)
        limit=payload.get("limit",5)
        if side not in ("origin","destination") or type(radius) is not int or radius not in (400,800) or type(limit) is not int or not 1<=limit<=5:
            raise BadRequest("Choose From or To, 400 or 800 metre radius, and up to five candidates.")
        try:
            matches=places.search_places(name,20)
        except (places.PlaceDataUnavailable,ValueError):
            raise Unavailable("Local public gazetteer unavailable.") from None
        exact=[m for m in matches if m.get("name")==name and m.get("kind")==kind and m.get("coordinate_basis")==basis
               and m.get("lat")==landmark["lat"] and m.get("lon")==landmark["lon"]]
        if len(exact)!=1:
            raise BadRequest("Select the exact public named place first; its coordinate was not matched.")
        def scope():
            rows=[]
            for path in (self.index_dir/'bus.sqlite3',self.walk_dir/'walk.sqlite3'):
                for suffix in ('-wal','-journal'):
                    if path.with_name(path.name+suffix).exists():raise Unavailable('Local access source has an active journal.')
                stat=path.stat();rows.append((stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns))
            return tuple(rows)
        try:before=scope() if eligible_screening else None
        except OSError:raise Unavailable('Local access source unavailable.') from None
        graph=WalkingGraph(self.walk_dir)
        if not graph.available:
            raise Unavailable("Build the local walking index before finding mapped access points.")
        try:
            with closing(self._index("bus")) as bus:
                result=suggest_access_points(bus,graph,exact[0],"access" if side=="origin" else "egress",radius_m=radius,limit=limit,**({'eligible_screening':True} if eligible_screening else {}))
                if eligible_screening:
                    try:unchanged=scope()==before
                    except OSError:unchanged=False
                    cov=result.get('coverage',{})
                    bounds={'path_checks':MAX_PATH_CHECKS,'candidate_checks':MAX_CANDIDATE_CHECKS,'stop_snap_checks':MAX_STOP_SNAP_CHECKS,
                            'independent_directed_proof_checks':MAX_PATH_CHECKS,'snap_screen_rejections':MAX_CANDIDATE_CHECKS*MAX_STOP_SCREEN_CANDIDATES}
                    if (not unchanged or cov.get('eligible_screening') is not True or cov.get('max_stop_screen_candidates_per_point')!=MAX_STOP_SCREEN_CANDIDATES
                            or any(type(cov.get(k)) is not int or not 0<=cov[k]<=n for k,n in bounds.items())
                            or cov['independent_directed_proof_checks']>cov['path_checks']):
                        raise Unavailable('Local access screening scope could not be verified.')
            return {**result,"landmark":{k:exact[0][k] for k in ("name","kind","lat","lon","coordinate_basis")},
                    "side":side,"network":"bus_only"}
        finally:
            close=getattr(graph,"close",None)
            if callable(close):close()

    def _stop_board(self,payload):
        from . import stop_board
        _fields(payload,{"stop_id"},{"depart_at","live"})
        stop_id=_text(payload["stop_id"],"bus stop ID")
        live_requested=_boolean(payload,"live")
        if live_requested and "depart_at" in payload:
            raise BadRequest("Live departure evidence is available only for the current board, without a historical or future time override.")
        at=_instant(payload["depart_at"]) if payload.get("depart_at") not in (None,"") else self._now()
        with closing(self._index("bus")) as conn:
            if not live_requested:
                return stop_board.departures(conn,stop_id,at)
            from . import stop_board_live
            board,candidates=stop_board.departures_with_candidates(conn,stop_id,at)
            engine=None
            if board.get("status")=="ok" and any(c is not None for c in candidates):
                try:
                    engine=self._new_live()
                except Exception:
                    engine=None
            return stop_board_live.annotate(board,candidates,conn,engine,int(at.timestamp()),completion_clock=self._epoch)

    def _map_snapshot(self, payload):
        _fields(payload, {"mode", "live"}, {"route_ids"})
        mode = _mode(payload["mode"])
        if not _boolean(payload, "live"):
            raise BadRequest("Turn on the live layer to request a fresh observation.")
        routes = payload.get("route_ids", [])
        if not isinstance(routes, list) or len(routes) > 10:
            raise BadRequest("Select up to 10 exact route IDs.")
        route_ids = list(dict.fromkeys(_text(r, "route ID") for r in routes))
        if mode != "bus":
            return map_snapshot.unsupported(self._epoch())
        if not route_ids:
            raise BadRequest("Check and select a bus journey before requesting route observations.")
        # A selected-route layer needs a validated catalog. Empty service
        # tables must not bypass route validation or authorize a journey.
        with closing(self._index(mode, catalog_only=True)) as conn:
            if any(not conn.execute("SELECT 1 FROM routes WHERE route_id=?", (rid,)).fetchone() for rid in route_ids):
                raise BadRequest("Choose only exact indexed routes from a supported bus journey.")
            result=map_snapshot.snapshot(self._fetch,self._epoch(),conn,route_ids,clock=self._epoch)
        # No unrelated or unidentified vehicle coordinates cross the local API.
        selected=[point for point in result.get("observations",[]) if point.get("association")=="selected_route" and point.get("route_id") in route_ids]
        catalog=result.get("route_catalog",{})
        ids={point["route_id"] for point in selected}
        result.update(observations=selected,displayed_count=len(selected),
                      route_catalog={rid:catalog[rid] for rid in ids if rid in catalog},
                      truncated=(result.get("matched_route_count") or 0)>len(selected))
        if result.get("status")=="fresh_observations":
            result["reason"]=("Fresh matched route observations; exact trip, boarding and arrivals remain unverified."
                              if selected else "No fresh observation matched the selected route. Current service is unknown.")
            if result.get("static_version_match") is not True:
                result["reason"]="The feed version does not match the indexed schedule. No route observations are shown; service remains unknown."
        return result

    def _assess_plan(self, saved, depart, deadline, live_requested, *, remember, saved_profile):
        mode = saved["mode"]
        prior = commutes.get_commute_observation(self.memory_db, saved["name"]) if saved_profile else None
        if prior is not None:
            prior = {"historical_only": True, **prior}
        retained = []
        rejected = 0
        annotation = {"status": "not_evaluated"}
        plan_meta = {}
        # If departure already exceeds the saved same-day deadline, preserve
        # the missed constraint instead of silently moving it to tomorrow.
        with closing(self._index(mode)) as conn:
            planned = routing.plan_journeys(conn, saved["origin_id"], saved["destination_id"],
                                            depart, saved["max_transfers"], limit=5)
            plan_meta = _safe_metadata(planned.get("evidence", {}))
            if planned.get("status") == "invalid_request":
                raise BadRequest("Exact stop IDs are not valid in the current schedule index.")
            for journey in planned.get("journeys", []):
                end = _end_time(journey)
                if deadline is not None and (end is None or end > deadline):
                    rejected += 1
                    continue
                _add_names(conn, journey, self.shape_dir)
                if deadline is not None:
                    journey["scheduled_deadline_status"] = "schedule_suggests_within_deadline"
                    journey["deadline"] = {"arrive_by": deadline.isoformat(),
                                           "status": "estimated_within_deadline",
                                           "note": "Schedule/headway comparison only; not guaranteed arrival."}
                retained.append(journey)
            selected = retained[0] if retained else None
            if selected is not None and live_requested:
                try:
                    value = self._new_live().check(mode, selected, conn)
                    annotation = agent._safe_live(value)
                    if not isinstance(annotation, dict) or not isinstance(annotation.get("status"), str):
                        annotation = {"status": "unknown", "reason": "Live evidence could not be checked."}
                except Exception:
                    annotation = {"status": "unknown", "reason": "Live evidence could not be checked."}

        observation_change = None
        if remember:
            observation_change = {"changed": False, "note": "No qualifying fresh direct bus observation to remember."}
            if live_requested and mode == "bus" and selected is not None and len(selected["legs"]) == 1:
                legs = annotation.get("legs") or []
                source = (annotation.get("source_details") or {}).get("vehicle_positions") or {}
                version = annotation.get("static_feed_version")
                current = self._epoch()
                checked_at = annotation.get("checked_at")
                observed_at = source.get("timestamp")
                if (len(legs) == 1 and isinstance(legs[0], dict)
                    and legs[0].get("route_id") == selected["legs"][0]["route_id"]
                    and legs[0].get("status") in {"route_observed", "provider_matched_trip",
                                                "board_prediction_available", "leg_prediction_available"}
                    and type(legs[0].get("matched_buses")) is int and legs[0]["matched_buses"] > 0
                    and source.get("status") == "fresh" and source.get("version_matches") is True
                    and version == plan_meta.get("feed_version")
                    and annotation.get("static_sha256") == plan_meta.get("sha256")
                    and type(checked_at) is int and type(observed_at) is int
                    and 0 < observed_at <= checked_at <= current
                    and fresh(observed_at, current, BUS_MAX_AGE)
                    and fresh(checked_at, current, BUS_MAX_AGE)):
                    observation_change = commutes.record_commute_observation(
                        self.memory_db, saved["name"], {
                            "status": "route_observed",
                            "matched_buses": legs[0]["matched_buses"],
                            "feed_timestamp": source.get("timestamp"),
                            "static_feed_version": version,
                            "static_route_id": selected["legs"][0]["route_id"],
                        }, annotation["checked_at"])
        decision = decisions.assess(selected, annotation if live_requested else None,
                                    arrive_by=deadline.isoformat() if deadline else None)
        return {
            "status": "ok" if retained else "no_route",
            "commute": self._named(saved),
            "saved_profile": saved_profile,
            "depart_at": depart.isoformat(),
            "arrive_by": deadline.isoformat() if deadline else None,
            "journeys": retained,
            "selected": 0 if retained else None,
            "deadline_excluded": rejected,
            "decision": decision,
            "evidence": plan_meta,
            "live_requested": live_requested,
            "live_evidence": annotation,
            "previous_observation": prior,
            "observation_change": observation_change,
            "checked_at": self._now().isoformat(),
            "note": "Only the first deadline-fitting static itinerary is checked for independent live evidence. "
                    "A schedule is not a guaranteed arrival or service status."
        }

    def _ask(self, payload):
        _fields(payload, {"name"}, {"depart_at", "live", "question"})
        saved = self._saved(payload["name"])
        depart = self._depart(payload, saved)
        deadline = _deadline(saved, depart)
        live_requested = _boolean(payload, "live")
        extra = _text(payload.get("question", ""), "question", MAX_QUESTION, allow_blank=True)
        if self.model_factory is None and not self._configured():
            raise Unavailable("The optional Gemini model is not configured.")
        # Confirm the selected saved commute still exists in the current index
        # before a model call that might incur usage.
        with closing(self._index(saved["mode"])) as conn:
            for key in ("origin_id", "destination_id"):
                if not conn.execute("SELECT 1 FROM stops WHERE stop_id=?", (saved[key],)).fetchone():
                    raise BadRequest("A saved stop ID is no longer in this schedule index.")
        # Exact selected name, direction, mode and date are trusted UI inputs;
        # optional question cannot expand the tool authorization.
        question = (
            f"Retrieve the saved commute named {saved['name']}. The exact name is {saved['name']}. "
            f"Plan {saved['mode']} from {saved['origin_id']} to {saved['destination_id']} "
            f"at {depart.isoformat()} with the saved deadline and maximum {saved['max_transfers']} transfers. "
            + ("Check independent live evidence for the earliest fitting journey J1 only. "
               if live_requested else "Schedule only, no live data. ")
            + (f"Optional question about the selected journey only: {extra}" if extra.strip() else "")
        )
        try:
            delegate = self.model_factory() if self.model_factory is not None else GeminiModel()
            model = _ScopedModel(delegate, saved, depart, deadline, live_requested)
            optional_live = self._new_live() if live_requested else None
            return agent.run_agent(question, model=model, index_dir=self.index_dir,
                                   memory_db=self.memory_db, clock=self._now,
                                   live=optional_live, max_steps=6)
        except Exception:
            return {"status": "unavailable", "answer": "The optional model could not complete this request.",
                    "evidence": [], "trace": []}

    def _replay(self, payload):
        _fields(payload, {"scenario"})
        scenario = _text(payload["scenario"], "replay scenario", 40)
        try:
            result = decisions.replay(scenario)
        except ValueError:
            raise BadRequest("Unknown synthetic replay scenario.") from None
        return {"status": "ok", **result}

    def dispatch(self, action, payload):
        """Perform one explicitly selected action; no hidden network polling."""
        self._purge()
        handlers = {"recommend": self._recommend, "search": self._search, "save": self._save, "forget": self._forget,
                    "check": self._check, "ask": self._ask, "replay": self._replay,
                    "plan": self._plan, "multimodal": self._multimodal, "nearby": self._nearby, "nearby-walk":self._nearby_walk, "bus-walk-transfer":self._bus_walk_transfer,"auto-bus-walk-transfer":self._auto_bus_walk_transfer,"auto-bus-decision":self._auto_bus_decision,"save-auto-commute":self._save_auto_commute,"list-auto-commutes":self._list_auto_commutes,"check-auto-commute":self._check_auto_commute,"auto-commute-history":self._auto_commute_history,"auto-commute-agent":self._auto_commute_agent,"auto-watch-start":self._auto_watch_start,"auto-watch-refresh":self._auto_watch_refresh,"auto-watch-status":self._auto_watch_status,"auto-watch-stop":self._auto_watch_stop,"auto-departure-advisor":self._auto_departure_advisor,"forget-auto-commute":self._forget_auto_commute, "places": self._places, "point-catalog": self._point_catalog, "auto-point-bus": self._auto_point_bus, "map-snapshot": self._map_snapshot,
                    "save-point-commute":self._save_point_commute,"check-point-commute":self._check_point_commute,
                    "forget-point-commute":self._forget_point_commute,"point-history":self._point_history,"departure-advisor":self._departure_advisor,
                    "watch-start":self._watch_start,"watch-refresh":self._watch_refresh,"watch-stop":self._watch_stop,"stop-board":self._stop_board,"access-points":self._access_points}
        if not isinstance(action, str) or action not in handlers:
            return {"status": "invalid_request", "error": "Unknown console action."}
        with self._actions:
            try:
                return handlers[action](payload)
            except BadRequest as exc:
                return {"status": "invalid_request", "error": str(exc)}
            except Unavailable as exc:
                return {"status": "unavailable", "error": str(exc)}
            except (ValueError, TypeError, OverflowError):
                return {"status": "invalid_request", "error": "Invalid console request."}
            except Exception:
                return {"status": "unavailable", "error": "The requested local operation could not be completed."}
