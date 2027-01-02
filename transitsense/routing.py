"""Deterministic GTFS schedule itineraries for one indexed operator feed.

A route is a static, calendar-qualified itinerary, never a claim about actual
vehicle location or live punctuality. Frequency-based estimates assume the
published operating pattern; they are not guaranteed arrival predictions.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import math
import sqlite3
from time import monotonic

from . import search_limits

IST = timezone(timedelta(hours=5, minutes=30), "IST")
SEARCH_SECONDS = 24 * 60 * 60
MAX_SERVICE_LOOKBACK = 7
ASSUMED_TRANSFER_SECONDS = 5 * 60
CHUNK = 500
POINT_SAME_STOP_SCAN_SECONDS = 3.0
POINT_SAME_STOP_SCAN_CHECKS = 20_000
EARLY_SCAN_MIN_TRIPS = 96
EARLY_SCAN_SECONDS = 2 * 60 * 60


@dataclass(frozen=True)
class StopTime:
    sequence: int
    stop_id: str
    arrival: int | None
    departure: int | None
    timepoint: int | None
    pickup_type: int | None
    drop_off_type: int | None

    @property
    def can_board(self) -> bool:
        # Types 2 and 3 require arrangements not modeled by this planner.
        return self.pickup_type in (None, 0) and self.departure is not None

    @property
    def can_alight(self) -> bool:
        return self.drop_off_type in (None, 0) and self.arrival is not None


@dataclass(frozen=True)
class Trip:
    trip_id: str
    route_id: str
    service_id: str
    headsign: str | None
    direction_id: int | None


@dataclass(frozen=True)
class Segment:
    trip: Trip
    board: StopTime
    alight: StopTime


@dataclass(frozen=True)
class Boarding:
    shift_lo: int
    shift_hi: int
    basis: str
    service_date: date
    # For exact schedules, both shifts are equal. For frequency templates,
    # shifts include the offset from the template's first departure.


def _query(conn, sql, params=()):
    cursor = conn.cursor()
    cursor.row_factory = sqlite3.Row
    return cursor.execute(sql, params).fetchall()


def _chunks(values, size=CHUNK):
    values = sorted(set(values))
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _marks(chunk):
    return ",".join("?" for _ in chunk)


def _iso(seconds):
    return datetime.fromtimestamp(seconds, IST).isoformat()


def _midnight(day):
    return int(datetime.combine(day, time(), IST).timestamp())


def _expand_stop(conn, stop_id):
    rows = _query(conn, "SELECT stop_id, location_type FROM stops WHERE stop_id=?", (stop_id,))
    if not rows or rows[0]["location_type"] not in (None, 0, 1):
        return set()
    out = {stop_id} if rows[0]["location_type"] != 1 else set()
    # Only a selected station expands to its explicitly identified platforms.
    if rows[0]["location_type"] == 1:
        out.update(row["stop_id"] for row in _query(
            conn, "SELECT stop_id FROM stops WHERE parent_station=? AND "
                  "(location_type=0 OR location_type IS NULL)", (stop_id,)))
    return out


def _active_days(conn, services, dates):
    answer = defaultdict(list)
    for group in _chunks(services):
        days = [d.strftime("%Y%m%d") for d in dates]
        schedules = {r["service_id"]: r for r in _query(
            conn, f"SELECT * FROM calendar WHERE service_id IN ({_marks(group)})", group)}
        overrides = defaultdict(set)
        # Identical duplicate rows do not matter; conflicting exceptions are
        # rejected conservatively (a removal takes precedence).
        for row in _query(conn, f"SELECT * FROM calendar_dates WHERE "
                          f"service_id IN ({_marks(group)}) AND date IN ({_marks(days)})",
                          [*group, *days]):
            overrides[(row["service_id"], row["date"])].add(row["exception_type"])
        for service in group:
            for day, day_key in zip(dates, days):
                exception = overrides.get((service, day_key), set())
                if 2 in exception:
                    continue
                if 1 in exception:
                    answer[service].append(day)
                    continue
                row = schedules.get(service)
                weekday = ("monday", "tuesday", "wednesday", "thursday", "friday",
                           "saturday", "sunday")[day.weekday()]
                if row is not None and row["start_date"] and row["end_date"] and (
                        row["start_date"] <= day_key <= row["end_date"]) and row[weekday] == 1:
                    answer[service].append(day)
    return answer


def _trips_at(conn, ids):
    trips = {}
    for group in _chunks(ids):
        for r in _query(conn, f"SELECT DISTINCT t.trip_id,t.route_id,t.service_id,t.headsign,t.direction_id "
                        f"FROM stop_times s JOIN trips t ON t.trip_id=s.trip_id "
                        f"WHERE s.stop_id IN ({_marks(group)})", group):
            trips[r["trip_id"]] = Trip(r["trip_id"], r["route_id"], r["service_id"],
                                              r["headsign"], r["direction_id"])
    return trips


def _direct_trips(conn, origin, destination):
    """Prune endpoint-only and reverse trips before loading full timetables.

    Any ordered pair qualifies here. The full sequence checks below still
    validate loops, chronology, boarding permissions and calendar eligibility.
    """
    trips = {}
    for starts in _chunks(origin, CHUNK // 2):
        for ends in _chunks(destination, CHUNK // 2):
            rows = _query(conn, f"""
                SELECT DISTINCT t.trip_id,t.route_id,t.service_id,t.headsign,t.direction_id
                FROM stop_times a JOIN trips t ON t.trip_id=a.trip_id
                WHERE a.stop_id IN ({_marks(starts)}) AND EXISTS (
                    SELECT 1 FROM stop_times b WHERE b.stop_id IN ({_marks(ends)})
                    AND b.trip_id=a.trip_id AND b.sequence>a.sequence)
                """, [*starts, *ends])
            for row in rows:
                trips[row["trip_id"]] = Trip(*row)
    return trips


def _times_for(conn, trip_ids):
    sequences = defaultdict(list)
    cached = search_limits.timetable(conn)
    missing = []
    for key in trip_ids:
        if cached and key in cached:
            sequences[key] = cached[key]
        else:
            missing.append(key)
    for group in _chunks(missing):
        if search_limits.stopped():
            break
        cursor = conn.cursor()
        cursor.row_factory = None  # Stream tuples. Do not retain a second full copy of each batch.
        for row in cursor.execute("SELECT trip_id,sequence,stop_id,arrival,departure,timepoint,"
                                 "pickup_type,drop_off_type FROM stop_times WHERE trip_id IN "
                                 f"({_marks(group)}) ORDER BY trip_id,sequence", group):
            sequences[row[0]].append(StopTime(*row[1:]))
        if cached is not None:
            for key in group:
                search_limits.remember_times(conn, key, sequences[key])
    return sequences


def _frequencies(conn, trip_ids):
    frequencies = defaultdict(list)
    for group in _chunks(trip_ids):
        rows = _query(conn, f"SELECT * FROM frequencies WHERE trip_id IN ({_marks(group)})",
                      group)
        for r in rows:
            frequencies[r["trip_id"]].append((r["start_time"], r["end_time"],
                r["headway_secs"], r["exact_times"]))
    return frequencies


def _frequency_window(base, offset, start, end, headway, exact, ready, horizon):
    """Return a usable boarding interval in the same time frame as ready."""
    if not all(isinstance(v, int) for v in (start, end, headway)) or (
            headway <= 0 or start >= end or exact not in (None, 0, 1)):
        return None
    lower, upper = base + start + offset, base + end + offset
    if exact == 1:
        n = max(0, (ready - lower + headway - 1) // headway)
        departure = lower + n * headway
        if departure < upper and departure <= horizon:
            return departure, departure
    else:
        earliest = max(ready, lower)
        latest = earliest + headway
        # End is exclusive. Require enough service for a full headway.
        if earliest < upper and latest <= upper and latest <= horizon:
            return earliest, latest
    return None


def _next_boarding(trip, board, approximate, ready, horizon, active, times, frequencies):
    """Find the earliest boarding by conservative upper-bound time.

    For exact_times=0, retain a window of one published headway rather than
    claiming the vehicle leaves at start_time + n*headway. No candidate is
    offered when insufficient service time remains for that full estimate.
    """
    board_time = board.departure
    if board_time is None:
        return None
    candidates = []
    for service_date, base in active[trip.service_id]:
        if trip.trip_id not in frequencies:
            departure = base + board_time
            if ready <= departure <= horizon:
                basis = "schedule_approximate" if approximate else "schedule"
                candidates.append(Boarding(base, base, basis, service_date))
            continue
        first_departure = times[trip.trip_id][0].departure
        if first_departure is None:
            continue
        offset = board_time - first_departure
        if offset < 0:
            continue
        for start, end, headway, exact in frequencies[trip.trip_id]:
            window = _frequency_window(base, offset, start, end, headway, exact, ready, horizon)
            if window is None:
                continue  # Never use a malformed frequency as a fixed schedule.
            basis = "frequency_estimated"
            if exact == 1:
                basis = "schedule_approximate" if approximate else "frequency_exact"
            lo, hi = window
            candidates.append(Boarding(lo - board_time, hi - board_time, basis, service_date))
    if not candidates:
        return None
    return min(candidates, key=lambda b: (b.shift_hi, b.shift_lo, b.basis))


def _make_leg(segment, boarding):
    board_lo = boarding.shift_lo + segment.board.departure
    board_hi = boarding.shift_hi + segment.board.departure
    arrive_lo = boarding.shift_lo + segment.alight.arrival
    arrive_hi = boarding.shift_hi + segment.alight.arrival
    inexact = boarding.basis == "frequency_estimated"
    leg = {
        "trip_id": segment.trip.trip_id,
        "route_id": segment.trip.route_id,
        "headsign": segment.trip.headsign,
        "direction_id": segment.trip.direction_id,
        "from_stop_id": segment.board.stop_id,
        "to_stop_id": segment.alight.stop_id,
        "from_sequence": segment.board.sequence,
        "to_sequence": segment.alight.sequence,
        "service_date": boarding.service_date.isoformat(),
        "departure": None if inexact else _iso(board_lo),
        "arrival": None if inexact else _iso(arrive_lo),
        "timing_basis": boarding.basis,
    }
    if inexact:
        leg.update(
            departure_window=[_iso(board_lo), _iso(board_hi)],
            arrival_window=[_iso(arrive_lo), _iso(arrive_hi)],
            note="Estimated window from published headway, not a live ETA or guaranteed departure.",
        )
    elif boarding.basis == "schedule_approximate":
        leg["note"] = "GTFS approximate/interpolated timing; not a live ETA."
    return leg, board_lo, board_hi, arrive_lo, arrive_hi


def _transfer_edges(conn, arriving, departing):
    """Only explicit transfer links or exact same stopping-place IDs.

    Parent station IDs can apply to their actual platform children. Do not
    infer links based on stop name or geographic proximity.
    """
    # Reject non-platform occurrences *before* they can take a result
    # slot. Old indexes may contain stop times at a station or entrance.
    parent_children = defaultdict(set)
    boardable = set()
    for ids in _chunks(arriving | departing):
        for sid, parent in conn.execute(
                f"SELECT stop_id,parent_station FROM stops WHERE stop_id IN ({_marks(ids)}) "
                "AND (location_type=0 OR location_type IS NULL)", ids):
            boardable.add(sid)
            if parent:
                parent_children[parent].add(sid)
    arriving &= boardable
    departing &= boardable

    # (from, to) -> (specificity, allowed, min time, evidence type)
    rules = {}
    for r in _query(conn, "SELECT * FROM transfers"):
        start, end = r["from_stop_id"], r["to_stop_id"]
        type_ = r["transfer_type"]
        if type_ is None:
            type_ = 0
        # In-seat and unsupported types are not assumed possible.
        allowed = type_ in (0, 1, 2)
        seconds = r["min_transfer_time"]
        if type_ == 2 and (seconds is None or seconds < 0):
            allowed = False
        if seconds is not None and seconds < 0:
            allowed = False
        seconds = ASSUMED_TRANSFER_SECONDS if seconds is None else seconds
        for a in ({start} | parent_children[start]) & arriving:
            for b in ({end} | parent_children[end]) & departing:
                inherited = r["inherited_endpoints"] if "inherited_endpoints" in r.keys() else 0
                specificity = int(a == start) + int(b == end) - inherited
                key = (a, b)
                old = rules.get(key)
                evidence = ("gtfs_transfer_assumed_buffer" if r["min_transfer_time"] is None
                            else "gtfs_transfer")
                if old is None or specificity > old[0]:
                    rules[key] = (specificity, allowed, seconds, evidence)
                elif specificity == old[0]:
                    if not allowed or not old[1]:
                        rules[key] = (specificity, False, max(seconds, old[2]), evidence)
                    elif seconds > old[2]:
                        rules[key] = (specificity, True, seconds, evidence)
    for stop in arriving & departing:
        if (stop, stop) not in rules:
            rules[(stop, stop)] = (0, True, ASSUMED_TRANSFER_SECONDS,
                                  "same_stop_assumed_buffer")
    out = defaultdict(list)
    for (a, b), (_, allowed, seconds, evidence) in sorted(rules.items()):
        if allowed:
            out[a].append((b, seconds, evidence))
    return out


def plan_journeys(conn: sqlite3.Connection, origin_id: str, destination_id: str,
                  depart_at: datetime, max_transfers: int = 1, limit: int = 5, *, same_stop_only=False) -> dict:
    """Return schedule-based itineraries for exact stop IDs in one feed.

    The search horizon covers departures within 24 hours, and service days
    up to seven preceding local days through tomorrow, as on the stop board.
    A same-stop transfer without explicit GTFS rules uses a documented
    five-minute assumed buffer. No unverified cross-operator links.
    """
    started = monotonic() if same_stop_only else None
    args = (conn, origin_id, destination_id, depart_at, max_transfers, limit, same_stop_only, started)
    first = _schedule_scan(*args, early=True, checks=0)
    resume = first.pop("_widen", None)
    if resume is None:
        return first
    # Both passes share a pinned transaction, the clock and the work cap.
    # Keep verified rows even if the wider scan reaches its limit before
    # it revisits the best transfer or receives a SQLite interrupt.
    checks = first.get("same_stop_transfer_search", {}).get("checks", 0)
    try:
        return _schedule_scan(*args, early=False, checks=checks, **resume)
    except sqlite3.OperationalError as exc:
        reason = search_limits.stopped()
        if not reason or getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
            raise
        _incomplete(first, reason, same_stop_only, checks)
        return first


def _incomplete(base, reason, same_stop_only, checks):
    base["coverage"] = {"search_truncated": True, "truncation_reason": reason}
    if same_stop_only:
        base["same_stop_transfer_search"] = {"truncated": True, "truncation_reason": reason,
            "checks": checks, "max_checks": POINT_SAME_STOP_SCAN_CHECKS,
            "soft_budget_seconds": POINT_SAME_STOP_SCAN_SECONDS}
    base["notes"].append("Schedule search incomplete. Other routes may exist.")


def _early_trips(conn, origin, destination, trips, active, ready, cutoff, changes):
    """A trip arriving by cutoff must touch its endpoint during this interval.

    Include every occurrence, even on a loop or a previous service day. Use
    only for singleton exact stops on a fixed timetable in a read snapshot.
    """
    keep = set()
    select = "SELECT trip_id,{} FROM stop_times WHERE stop_id=?"
    if changes:
        queries = [(select.format("departure"), (origin,)), (select.format("arrival"), (destination,))]
    else:
        # At a busy origin most departures may never serve this destination.
        # Read all occurrences of the already-qualified direct trips, in
        # bounded groups. Keep both endpoint scans for a possible change.
        queries = ((select.format("departure") + f" AND trip_id IN ({_marks(group)})", [origin, *group])
                   for group in _chunks(trips))
    for statement, params in queries:
        if search_limits.stopped():
            break
        rows = conn.execute(statement, params)
        for i, (key, seconds) in enumerate(rows):
            if i % 256 == 0 and search_limits.stopped():
                break
            trip = trips.get(key)
            if trip is not None and seconds is not None and any(
                    ready <= midnight + seconds <= cutoff for _, midnight in active[trip.service_id]):
                keep.add(key)
    return {key: trip for key, trip in trips.items() if key in keep}


def _schedule_scan(conn, origin_id, destination_id, depart_at, max_transfers, limit,
                   same_stop_only, transfer_started, *, early, checks, prefix=(),
                   earlier_ids=frozenset(), completed=None):
    evidence = {r["key"]: r["value"] for r in _query(conn, "SELECT * FROM metadata")}
    base = {
        "status": "no_route",
        "journeys": [],
        "evidence": evidence,
        "timing_scope": "static_schedule_and_headway_only",
        "live_status": "not_evaluated",
        "notes": [
            "A schedule-based possibility is not verification of current service or punctuality.",
            "No bus–metro or name/proximity-inferred transfers.",
            "Same-stop transfers lacking explicit times use an assumed five-minute buffer, "
            "not an operator-verified connection.",
        ],
    }
    if not isinstance(depart_at, datetime) or depart_at.utcoffset() is None:
        return {**base, "status": "invalid_request", "error": "depart_at must include a timezone"}
    if (max_transfers not in (0, 1) or not isinstance(limit, int) or limit < 1
            or type(same_stop_only) is not bool or (same_stop_only and max_transfers != 1)):
        return {**base, "status": "invalid_request", "error": "Use max_transfers=0 or 1, positive limit, and opt-in same_stop_only only with max_transfers=1"}
    local = depart_at.astimezone(IST)
    ready = math.ceil(local.timestamp())
    horizon = ready + SEARCH_SECONDS
    base["depart_at"] = local.isoformat()

    def setup_stopped():
        reason = search_limits.stopped()
        if same_stop_only and monotonic() - transfer_started >= POINT_SAME_STOP_SCAN_SECONDS:
            reason = reason or "same_stop_transfer_time_budget"
        if not reason:
            return False
        _incomplete(base, reason, same_stop_only, checks)
        if prefix:
            base["journeys"] = [row[4] for row in prefix]
            base["status"] = "ok"
        return True

    if setup_stopped():
        return base
    origin = _expand_stop(conn, origin_id)
    destination = _expand_stop(conn, destination_id)
    if not origin or not destination or origin_id == destination_id:
        return {**base, "status": "invalid_request", "error": "Select two distinct, existing exact stop IDs"}
    if max_transfers:
        first_trips = _trips_at(conn, origin)
        last_trips = _trips_at(conn, destination)
        trips = {**first_trips, **last_trips}
    else:
        first_trips = trips = _direct_trips(conn, origin, destination)
        last_trips = {}
    dates = [local.date() + timedelta(days=i) for i in range(-MAX_SERVICE_LOOKBACK, 2)]
    days = _active_days(conn, (t.service_id for t in trips.values()), dates)
    # Convert service days to absolute IST instants once per request, even
    # when thousands of transfer combinations share the same calendar.
    midnights = {d: _midnight(d) for d in dates}
    active = {sid: [(d, midnights[d]) for d in days[sid]] for sid in {t.service_id for t in trips.values()}}
    trips = {key: trip for key, trip in trips.items() if active[trip.service_id]}
    if setup_stopped():
        return base
    cutoff = ready + EARLY_SCAN_SECONDS
    narrowed = False
    if (early and len(trips) >= EARLY_SCAN_MIN_TRIPS and (not max_transfers or same_stop_only)
            and len(origin) == len(destination) == 1 and search_limits.timetable(conn) is not None
            and conn.execute("SELECT 1 FROM frequencies LIMIT 1").fetchone() is None):
        selected = _early_trips(conn, next(iter(origin)), next(iter(destination)),
                                trips, active, ready, cutoff, same_stop_only)
        if len(selected) * 2 < len(trips):
            trips, narrowed = selected, True
    times = _times_for(conn, trips)
    if setup_stopped():
        return base
    frequencies = _frequencies(conn, trips)
    # Reject trips with contradictory known chronology. Intermediates may have
    # missing times, but published timestamps that go backwards are not valid.
    def coherent(sequence):
        previous = -1
        for st in sequence:
            for instant in (st.arrival, st.departure):
                if instant is not None:
                    if instant < previous:
                        return False
                    previous = instant
        return True

    # Downstream/upstream stops reachable on trips that serve the endpoints.
    # Retain ordered occurrences (not just route membership) to support loops.
    forward = defaultdict(list)
    backward = defaultdict(list)
    for index, (key, trip) in enumerate(trips.items()):
        if index % 64 == 0 and setup_stopped():
            return base
        seq = times[key]
        if not coherent(seq):
            continue
        if key in first_trips:
            for i, board in enumerate(seq):
                if board.stop_id not in origin or not board.can_board:
                    continue
                for alight in seq[i + 1:]:
                    if alight.can_alight and alight.arrival >= board.departure:
                        if max_transfers or alight.stop_id in destination:
                            forward[alight.stop_id].append(Segment(trip, board, alight))
        if key in last_trips and max_transfers:
            for i, alight in enumerate(seq):
                if alight.stop_id not in destination or not alight.can_alight:
                    continue
                for board in seq[:i]:
                    if board.can_board and alight.arrival >= board.departure:
                        backward[board.stop_id].append(Segment(trip, board, alight))

    results = list(prefix)
    seen = {row[3] for row in results}

    def collect(legs, first_lower, final_upper, *, transfer=None):
        # A strictly later result cannot enter a full retained class.
        if len(results) >= limit:
            ranked = [r for r in results if r[1] == len(legs)-1] if same_stop_only else results
            if len(ranked) >= limit and final_upper > ranked[-1][0]:
                return
        signature = tuple((leg["trip_id"], leg["from_sequence"], leg["to_sequence"],
                           leg["service_date"], leg["departure"] or tuple(leg["departure_window"]))
                          for leg in legs)
        if signature in seen:
            return
        seen.add(signature)
        basis = legs[0]["timing_basis"]
        if any(l["timing_basis"] == "frequency_estimated" for l in legs):
            basis = "frequency_estimated"
        elif any(l["timing_basis"] == "schedule_approximate" for l in legs):
            basis = "schedule_approximate"
        elif any(l["timing_basis"] == "frequency_exact" for l in legs):
            basis = "frequency_exact"
        journey = {"legs": legs, "transfers": len(legs) - 1, "timing_basis": basis,
                   "route_validity": "static_network_supported", "evidence": evidence,
                   "live_status": "not_evaluated"}
        if transfer is not None:
            journey["transfer"] = transfer
            if "assumed_buffer" in transfer["basis"]:
                journey["route_validity"] = "static_network_supported_with_assumed_transfer"
                journey["transfer"]["note"] = ("Assumed minimum buffer; not an operator-verified "
                                                 "or guaranteed connection.")
        row = (final_upper, len(legs) - 1, first_lower, signature, journey)
        results.append(row)
        # Keep only the requested number of ranked candidates so the transfer
        # pair count doesn't determine memory use.
        results.sort(key=lambda r: (r[0], r[1], r[2], repr(r[3])))
        if same_stop_only:
            # Preserve direct and transfer classes in a bounded ranked set.
            group = [r for r in results if r[1] == len(legs)-1]
            if len(group) > limit:
                dropped = group[-1]
                results.remove(dropped); seen.remove(dropped[3])
        elif len(results) > limit:
            seen.remove(results.pop()[3])

    @lru_cache(maxsize=16384)
    def boarding_for(trip, board, approximate, earliest):
        return _next_boarding(trip, board, approximate, earliest, horizon,
                              active, times, frequencies)

    def leg_for(seg, earliest):
        approximate = seg.board.timepoint == 0 or seg.alight.timepoint == 0
        boarding = boarding_for(seg.trip, seg.board, approximate, earliest)
        return _make_leg(seg, boarding) if boarding else None

    for stop in sorted(destination):
        for segment in forward.get(stop, ()):
            if segment.trip.trip_id in earlier_ids:
                continue
            leg = leg_for(segment, ready)
            if leg:
                collect([leg[0]], leg[1], leg[4])

    completed = {} if completed is None else completed
    transfer_checks = checks
    transfer_truncated = False
    transfer_reason = None
    def transfer_allow(count=False):
        nonlocal transfer_checks, transfer_truncated, transfer_reason
        if not same_stop_only:
            return True
        if transfer_truncated:
            return False
        if search_limits.stopped():
            transfer_truncated, transfer_reason = True, search_limits.stopped()
            return False
        if monotonic() - transfer_started >= POINT_SAME_STOP_SCAN_SECONDS:
            transfer_truncated, transfer_reason = True, "same_stop_transfer_time_budget"
            return False
        if count and transfer_checks >= POINT_SAME_STOP_SCAN_CHECKS:
            transfer_truncated, transfer_reason = True, "same_stop_transfer_check_budget"
            return False
        if count:
            transfer_checks += 1
        return True

    if max_transfers and transfer_allow():
        edges = _transfer_edges(conn, set(forward), set(backward))
        for a, links in edges.items():
            if not transfer_allow():
                break
            if same_stop_only:
                # Honor prohibitions, eliminate cross-stop links, floor the wait.
                links = [(b, max(ASSUMED_TRANSFER_SECONDS, seconds), basis)
                         for b, seconds, basis in links if b == a]
                if not links:
                    continue
            # Widening can only add trips. The best two first trips per
            # route from the completed pass still dominate its other first
            # trips. Only new first trips need all the old onward checks.
            previous = completed.get(a)
            best_by_route = defaultdict(dict)
            for leg in previous or ():
                best_by_route[leg[0]["route_id"]][leg[0]["trip_id"]] = leg
            for segment in forward[a]:
                if previous is not None and segment.trip.trip_id in earlier_ids:
                    continue
                if not transfer_allow(count=True):
                    break
                leg = leg_for(segment, ready)
                if not leg:
                    continue
                by_trip = best_by_route[segment.trip.route_id]
                prev = by_trip.get(segment.trip.trip_id)
                if prev is None or (leg[4], leg[1]) < (prev[4], prev[1]):
                    by_trip[segment.trip.trip_id] = leg
            first_legs = [leg for per_trip in best_by_route.values()
                          for leg in sorted(per_trip.values(), key=lambda l: (l[4], l[1], l[0]["trip_id"]))[:2]]
            if narrowed:
                completed[a] = first_legs
            for b, seconds, basis in links:
                if not transfer_allow():
                    break
                added = ([s for s in backward[b] if s.trip.trip_id not in earlier_ids]
                         if previous is not None else None)
                for first in first_legs:
                    if not transfer_allow():
                        break
                    connection_ready = first[4] + seconds
                    # A later express can displace a slow first trip. Do
                    # not spend the narrow pass on changes that cannot
                    # arrive within it. Reconsider them in the wide pass.
                    if narrowed and connection_ready > cutoff:
                        continue
                    ranked = [r for r in results if r[1] == 1] if same_stop_only else results
                    if connection_ready > horizon or (len(ranked) >= limit and connection_ready > ranked[-1][0]):
                        continue
                    checked = (added is not None and first[0]["trip_id"] in earlier_ids
                               and connection_ready <= cutoff)
                    onward = added if checked else backward[b]
                    for segment in onward:
                        if not transfer_allow(count=True):
                            break
                        if first[0]["trip_id"] == segment.trip.trip_id:
                            continue
                        second = leg_for(segment, connection_ready)
                        if second:
                            collect([first[0], second[0]], first[1], second[4],
                                    transfer={"from_stop_id": a, "to_stop_id": b,
                                              "min_transfer_seconds": seconds,
                                              "basis": basis})
    if same_stop_only:
        transfer_allow()
        base["same_stop_transfer_search"] = {"truncated": transfer_truncated,
            "truncation_reason": transfer_reason, "checks": transfer_checks,
            "max_checks": POINT_SAME_STOP_SCAN_CHECKS,
            "soft_budget_seconds": POINT_SAME_STOP_SCAN_SECONDS}
        if transfer_truncated:
            base["notes"].append("Same-stop transfer scan was bounded/partial; other routes may exist.")

    # Signature contains mixed scalar/window types; compare repr only as a
    # deterministic tie-breaker, never as a timing priority.
    results.sort(key=lambda row: (row[0], row[1], row[2], repr(row[3])))
    if same_stop_only and limit >= 2:
        choices = []
        for group in (0, 1):
            best = next((r for r in results if r[1] == group), None)
            if best is not None:
                choices.append(best)
        sigs = {r[3] for r in choices}
        choices.extend(r for r in results if r[3] not in sigs)
        chosen = sorted(choices[:limit], key=lambda r: (r[0], r[1], r[2], repr(r[3])))
    else:
        chosen = results[:limit]
    if narrowed and not transfer_truncated:
        # Every omitted trip must depart or arrive after cutoff. Preserve
        # both reserved classes, including direct service on a later trip.
        classes = {row[1] for row in chosen}
        filled = len(chosen) == limit and chosen[-1][0] <= cutoff
        if same_stop_only and limit >= 2:
            filled = filled and 1 in classes and (0 in classes or first_trips.keys().isdisjoint(last_trips))
        if not filled:
            base["_widen"] = dict(prefix=chosen, earlier_ids=frozenset(trips), completed=completed)
    base["journeys"] = [row[4] for row in chosen]
    if base["journeys"]:
        base["status"] = "ok"
    else:
        base["notes"].append("No timed itinerary was verified within this search horizon; "
                             "a route may exist with unavailable timing or transfer data.")
    return base
