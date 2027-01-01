"""Local, exact-stop bus departure board from the versioned static GTFS index.

Never infer bus availability, countdowns, arrival predictions or stop identity
from current vehicle coordinates. All results describe the published schedule.
"""
from datetime import datetime, timedelta
import math
import unicodedata

from . import routing, shape_geometry

MAX_ROWS = 12
WINDOW_SECONDS = 3600
MAX_SERVICE_LOOKBACK = routing.MAX_SERVICE_LOOKBACK
NOTE = ("Published GTFS schedule for this exact stop, not a live arrival countdown. "
        "Actual departure, cancellation, boarding access and service are unverified.")
MAX_TRIPS = 2500
MAX_STOP_TIME_ROWS = 150000


def _public_label(value, limit=180):
    if not isinstance(value, str):
        return None
    cleaned = "".join(c for c in value if not unicodedata.category(c).startswith("C")).strip()
    return cleaned[:limit] or None


def _coherent(seq):
    previous = -1
    for stop in seq:
        for stamp in (stop.arrival, stop.departure):
            if stamp is not None:
                if type(stamp) is not int or stamp < previous:
                    return False
                previous = stamp
    return True


def _boardings(trip, board, seq, dates, frequencies, ready, horizon, limit):
    """Yield bounded exact occurrences or one honest headway window per period."""
    scheduled = board.departure
    if scheduled is None:
        return
    approximate = board.timepoint == 0
    if trip.trip_id not in frequencies:
        if scheduled >= (MAX_SERVICE_LOOKBACK + 1) * 86400:
            return
        for day in dates:
            departure = routing._midnight(day) + scheduled
            if ready <= departure <= horizon:
                yield day, departure, departure, "schedule_approximate" if approximate else "schedule"
        return
    first = seq[0].departure
    if first is None or scheduled < first:
        return
    offset = scheduled - first
    for day in dates:
        base = routing._midnight(day)
        for start, end, headway, exact in frequencies[trip.trip_id]:
            if (not all(type(v) is int for v in (start, end, headway)) or start < 0
                    or end <= start or headway <= 0 or exact not in (None, 0, 1)
                    or end + offset >= (MAX_SERVICE_LOOKBACK + 1) * 86400):
                continue
            lower, upper = base + start + offset, base + end + offset
            if exact == 1:
                n = max(0, (ready - lower + headway - 1) // headway)
                # Any later occurrences cannot rank above the first limit+1
                # occurrences of this same interval.
                for step in range(limit + 1):
                    departure = lower + (n + step) * headway
                    if departure >= upper or departure > horizon:
                        break
                    yield day, departure, departure, ("schedule_approximate" if approximate else "frequency_exact")
            else:
                lo = max(ready, lower)
                hi = lo + headway
                if lo < upper and hi <= upper and hi <= horizon:
                    yield day, lo, hi, "frequency_estimated"


def departures(conn, stop_id, depart_at, *, limit=MAX_ROWS):
    """Public schedule-only board; never returns private candidate identities."""
    return _departures(conn, stop_id, depart_at, limit=limit)


def departures_with_candidates(conn, stop_id, depart_at, *, limit=MAX_ROWS):
    """Internal aligned evidence identities. The HTTP response uses only the public board."""
    private = []
    result = _departures(conn, stop_id, depart_at, limit=limit, private=private)
    return result, private if result.get('status') == 'ok' else []


def _departures(conn, stop_id, depart_at, *, limit=MAX_ROWS, private=None):
    """Boardable departures in the next hour, earliest conservative bound first.

    Exact stop ID only. Repeated stop occurrences remain distinct. Service-day
    offsets through seven prior days and calendar exceptions are considered;
    malformed times and unavailable destinations are excluded conservatively.
    """
    if not isinstance(stop_id, str) or not stop_id or len(stop_id) > 256:
        return {"status": "invalid_request", "error": "Select an existing exact bus stop."}
    if not isinstance(depart_at, datetime) or depart_at.utcoffset() is None:
        return {"status": "invalid_request", "error": "Choose a dated departure time."}
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        return {"status": "invalid_request", "error": "Departure board limit exceeds twelve rows."}
    local = depart_at.astimezone(routing.IST)
    ready = math.ceil(local.timestamp())
    horizon = ready + WINDOW_SECONDS
    metadata = dict(conn.execute("SELECT key,value FROM metadata"))
    if metadata.get("mode") != "bus":
        return {"status": "invalid_request", "error": "Departure board requires the local bus schedule index."}
    stops = routing._query(conn, "SELECT name,location_type FROM stops WHERE stop_id=?", (stop_id,))
    if len(stops) != 1 or stops[0]["location_type"] not in (None, 0):
        return {"status": "invalid_request", "error": "Select an existing exact boardable bus stop."}
    stop_name = _public_label(stops[0]["name"]) or "Indexed bus stop"
    base = {"stop_name": stop_name, "depart_at": local.isoformat(),
            "window_end": routing._iso(horizon), "live_status": "not_evaluated",
            "timing_scope": "published_schedule_only", "note": NOTE,
            "feed_version": _public_label(metadata.get("feed_version")),
            "source_attribution": ("TGSRTC bus timetable via reclaim.city / India_GTFS."
                                   if ("bus", metadata.get("sha256")) in shape_geometry._PINNED_ARCHIVES
                                   else "Local indexed bus timetable (GTFS). Check the source and service date.")}

    # Use the indexed (stop_id,departure) window before reading full stop
    # sequences; otherwise a major terminal would load the entire day's
    # timetable just to show one hour. Frequency templates need independent
    # inclusion because their actual departures differ from template times.
    days = [local.date() + timedelta(days=n) for n in range(-MAX_SERVICE_LOOKBACK, 2)]
    ids = set()
    for day in days:
        base_epoch = routing._midnight(day)
        lo, hi = max(0, ready-base_epoch), horizon-base_epoch
        if lo > hi:
            continue
        rows = conn.execute("SELECT DISTINCT trip_id FROM stop_times WHERE stop_id=? "
                            "AND departure BETWEEN ? AND ? AND (pickup_type=0 OR pickup_type IS NULL) "
                            "LIMIT ?", (stop_id,lo,hi,MAX_TRIPS+1))
        ids.update(row[0] for row in rows)
        if len(ids) > MAX_TRIPS:
            break
    if len(ids) <= MAX_TRIPS:
        rows = conn.execute("SELECT DISTINCT s.trip_id FROM stop_times s JOIN frequencies f ON f.trip_id=s.trip_id "
                            "WHERE s.stop_id=? AND s.departure IS NOT NULL AND (s.pickup_type=0 OR s.pickup_type IS NULL) "
                            "LIMIT ?", (stop_id,MAX_TRIPS+1))
        ids.update(row[0] for row in rows)
    if len(ids) > MAX_TRIPS:
        return {**base, "status": "unavailable", "departures": [], "limited": True,
                "message": "This stop has too many indexed trips for the bounded departure board."}
    trips = {}
    for group in routing._chunks(ids):
        for row in routing._query(conn, f"SELECT trip_id,route_id,service_id,headsign,direction_id FROM trips "
                                  f"WHERE trip_id IN ({routing._marks(group)})",group):
            trips[row["trip_id"]] = routing.Trip(row["trip_id"],row["route_id"],row["service_id"],
                                                  row["headsign"],row["direction_id"])
    active = routing._active_days(conn, (trip.service_id for trip in trips.values()), days)
    trips = {tid: trip for tid, trip in trips.items() if active[trip.service_id]}
    # Protect the serial loopback console even for unusually large local
    # imported schedules. Count before materializing full trip sequences.
    row_count = 0
    for group in routing._chunks(trips):
        row_count += conn.execute(f"SELECT COUNT(*) FROM stop_times WHERE trip_id IN ({routing._marks(group)})", group).fetchone()[0]
        if row_count > MAX_STOP_TIME_ROWS:
            return {**base, "status": "unavailable", "departures": [], "limited": True,
                    "message": "This stop exceeds the bounded schedule inspection budget."}
    times = routing._times_for(conn, trips)
    frequencies = routing._frequencies(conn, trips)
    route_names, stop_names = {}, {}
    for group in routing._chunks(t.route_id for t in trips.values()):
        for row in routing._query(conn, f"SELECT route_id,short_name,long_name FROM routes WHERE route_id IN ({routing._marks(group)})", group):
            route_names[row["route_id"]] = (_public_label(row["short_name"]), _public_label(row["long_name"]))

    candidates = []
    seen = set()
    # Keep only limit+1 ranked results. The heap key includes private index
    # identity only internally; output has no route/trip IDs or coordinates.
    def collect(key, row, identity=None):
        if key in seen:
            return
        seen.add(key)
        candidates.append((key, row, identity))
        candidates.sort(key=lambda x: x[0])
        if len(candidates) > limit + 1:
            discarded, _, _ = candidates.pop()
            seen.remove(discarded)

    for tid, trip in trips.items():
        seq = times[tid]
        if not seq or not _coherent(seq) or trip.route_id not in route_names:
            continue
        number, route_name = route_names[trip.route_id]
        headsign = _public_label(trip.headsign)
        for i, board in enumerate(seq):
            if board.stop_id != stop_id or not board.can_board:
                continue
            # Do not show terminus/no onward stop or trips whose only remaining
            # stops cannot be alighted at by an ordinary passenger.
            final = next((s for s in reversed(seq[i + 1:]) if s.can_alight
                          and s.arrival >= board.departure), None)
            if final is None:
                continue
            destination_basis = "published_headsign" if headsign else "last_downstream_alightable_stop"
            destination = headsign
            if not destination:
                if final.stop_id not in stop_names:
                    record = conn.execute("SELECT name FROM stops WHERE stop_id=?", (final.stop_id,)).fetchone()
                    stop_names[final.stop_id] = _public_label(record[0]) if record else None
                destination = stop_names[final.stop_id]
            if not destination:
                destination_basis = "unavailable"
            for day, lo, hi, basis in _boardings(trip, board, seq, active[trip.service_id],
                                                frequencies, ready, horizon, limit):
                key = (hi, lo, tid, board.sequence, day.isoformat())
                row = {"route_number": number, "route_name": route_name,
                       "destination": destination, "destination_basis": destination_basis,
                       "departure": None if basis == "frequency_estimated" else routing._iso(lo),
                       "timing_basis": basis}
                if basis == "frequency_estimated":
                    row["departure_window"] = [routing._iso(lo), routing._iso(hi)]
                identity = None
                if private is not None and tid not in frequencies and basis in ('schedule','schedule_approximate'):
                    identity = (trip, board, final, day, lo, basis)
                collect(key, row, identity)
    result = [row for _, row, _ in candidates[:limit]]
    if private is not None:
        for _, _, identity in candidates[:limit]:
            leg = None
            if identity is not None:
                trip, board, final, day, lo, basis = identity
                if (type(board.sequence) is int and type(final.sequence) is int
                        and 0 <= board.sequence < final.sequence
                        and 0 <= board.departure <= final.arrival < (MAX_SERVICE_LOOKBACK+1)*86400):
                    shift = routing._midnight(day)
                    if shift + board.departure == lo:
                        try:
                            leg = {'trip_id':trip.trip_id,'route_id':trip.route_id,'service_date':day.isoformat(),
                                   'direction_id':trip.direction_id,'from_stop_id':board.stop_id,'to_stop_id':final.stop_id,
                                   'from_sequence':board.sequence,'to_sequence':final.sequence,
                                   'departure':routing._iso(lo),'arrival':routing._iso(shift+final.arrival),'timing_basis':basis}
                        except (OverflowError, ValueError, OSError):
                            pass
            private.append(leg)
    return {**base, "status": "ok" if result else "no_departures",
            "departures": result, "limited": len(candidates) > limit,
            "service_day_coverage": "up to seven preceding service dates; exact stop only"}
