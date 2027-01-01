"""Build local, versioned GTFS schedule indexes without extracting ZIP files.

Bus indexes contain only trips entirely inside the prototype's Hyderabad demo
bounding box. Metro indexes retain actual platform and parent-station IDs.
The database contains schedule facts, not cached live vehicle observations.
"""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from csv import DictReader
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from pathlib import Path
from . import USER_AGENT, search_limits
from urllib.request import Request, urlopen
from zipfile import ZipFile
import math
import os
import re
import sqlite3
import tempfile
import unicodedata

from .catalog import BUS_STATIC, METRO_STATIC
from .live import BBOX


MAX_ZIP = 40 * 1024 * 1024
MAX_MEMBER = 80 * 1024 * 1024
MAX_TOTAL = 192 * 1024 * 1024
BATCH = 2000
MAX_PROJECTED_TRANSFERS = 100_000

SCHEMA = """
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE stops(stop_id TEXT PRIMARY KEY,name TEXT,lat REAL,lon REAL,
                   parent_station TEXT,location_type INTEGER);
CREATE TABLE routes(route_id TEXT PRIMARY KEY,short_name TEXT,long_name TEXT);
CREATE TABLE trips(trip_id TEXT PRIMARY KEY,route_id TEXT,service_id TEXT,
                   headsign TEXT,direction_id INTEGER);
CREATE TABLE stop_times(trip_id TEXT,sequence INTEGER,stop_id TEXT,
                   arrival INTEGER,departure INTEGER,timepoint INTEGER,
                   pickup_type INTEGER,drop_off_type INTEGER,
                   PRIMARY KEY(trip_id,sequence));
CREATE TABLE calendar(service_id TEXT PRIMARY KEY,monday INTEGER,tuesday INTEGER,
                   wednesday INTEGER,thursday INTEGER,friday INTEGER,saturday INTEGER,
                   sunday INTEGER,start_date TEXT,end_date TEXT);
CREATE TABLE calendar_dates(service_id TEXT,date TEXT,exception_type INTEGER);
CREATE TABLE frequencies(trip_id TEXT,start_time INTEGER,end_time INTEGER,
                   headway_secs INTEGER,exact_times INTEGER);
CREATE TABLE transfers(from_stop_id TEXT,to_stop_id TEXT,transfer_type INTEGER,
                   min_transfer_time INTEGER);
"""

INDEXES = """
CREATE INDEX idx_stop_departure ON stop_times(stop_id, departure);
CREATE INDEX idx_stoptimes_trip_stop ON stop_times(trip_id, stop_id);
CREATE INDEX idx_stoptimes_stop_trip_sequence ON stop_times(stop_id,trip_id,sequence);
CREATE INDEX idx_trip_route_service ON trips(route_id,service_id);
CREATE INDEX idx_trip_service ON trips(service_id);
CREATE INDEX idx_stop_parent ON stops(parent_station);
CREATE INDEX idx_stop_name ON stops(name COLLATE NOCASE);
CREATE UNIQUE INDEX idx_calendar_dates ON calendar_dates(service_id,date);
CREATE INDEX idx_frequency_trip ON frequencies(trip_id,start_time);
CREATE INDEX idx_transfer_from ON transfers(from_stop_id,to_stop_id);
"""

_TIME = re.compile(r"^([0-9]+):([0-5][0-9]):([0-5][0-9])$")
_DATE = re.compile(r"^[0-9]{8}$")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _id(row, field):
    value = row.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing {field}")
    return value


def _integer(value, field, default=None, allowed=None):
    if value is None or value == "":
        return default
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"Invalid {field}: {value!r}")
    result = int(value)
    if allowed is not None and result not in allowed:
        raise ValueError(f"Invalid {field}: {value!r}")
    return result


def _required_int(row, field, allowed=None):
    return _integer(_id(row, field), field, allowed=allowed)


def _seconds(value):
    """GTFS times are service-day seconds, including times beyond midnight."""
    if value is None or value == "":
        return None
    match = _TIME.fullmatch(value)
    if not match:
        raise ValueError(f"Invalid GTFS time: {value!r}")
    hours, minutes, seconds = map(int, match.groups())
    result = hours * 3600 + minutes * 60 + seconds
    if result > 2**31 - 1:
        raise ValueError("GTFS time is too large")
    return result


def _date(value):
    if not _DATE.fullmatch(value):
        raise ValueError(f"Invalid GTFS service date: {value!r}")
    date(int(value[:4]), int(value[4:6]), int(value[6:8]))
    return value


def _coordinate(value, bound, field):
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {field}") from exc
    if not math.isfinite(result) or not -bound <= result <= bound:
        raise ValueError(f"Invalid {field}")
    return result


def _inside(lat, lon):
    return BBOX[0] <= lat <= BBOX[1] and BBOX[2] <= lon <= BBOX[3]


def _fetch(mode, zip_path):
    if zip_path is not None:
        path = Path(zip_path).expanduser()
        if path.stat().st_size > MAX_ZIP:
            raise ValueError("GTFS archive exceeds compressed size limit")
        with path.open("rb") as f:
            raw = f.read(MAX_ZIP + 1)
        source = f"local:{path.name}"
    else:
        source = BUS_STATIC if mode == "bus" else METRO_STATIC
        req = Request(source, headers={"User-Agent": USER_AGENT})
        with urlopen(req, timeout=60) as resp:
            raw = resp.read(MAX_ZIP + 1)
    if not raw or len(raw) > MAX_ZIP:
        raise ValueError("Empty or oversized GTFS archive")
    return raw, source


def _check_zip(z):
    files = z.infolist()
    if not files or len(files) > 128:
        raise ValueError("Invalid GTFS archive member count")
    names = [f.filename for f in files]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate ZIP member name")
    if (sum(f.file_size for f in files) > MAX_TOTAL
            or any(f.file_size > MAX_MEMBER or f.flag_bits & 1 for f in files)):
        raise ValueError("Oversized or encrypted GTFS archive member")
    required = {"agency.txt", "stops.txt", "routes.txt", "trips.txt", "stop_times.txt"}
    if not required.issubset(names):
        raise ValueError(f"Missing GTFS files: {', '.join(sorted(required - set(names)))}")
    if not {"calendar.txt", "calendar_dates.txt"}.intersection(names):
        raise ValueError("GTFS archive has neither calendar.txt nor calendar_dates.txt")


@contextmanager
def _rows(z, name, required=()):
    with z.open(name) as raw, TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        reader = DictReader(text)
        fields = reader.fieldnames
        if not fields or len(fields) != len(set(fields)) or not set(required).issubset(fields):
            raise ValueError(f"Missing or duplicate columns in {name}")
        def validated():
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError(f"Malformed row {reader.line_num} in {name}")
                yield row
        yield validated()


def _add_unique(mapping, key, value, label):
    if key in mapping:
        raise ValueError(f"Duplicate {label}: {key}")
    mapping[key] = value


def _catalog(z, mode):
    names = set(z.namelist())
    version = ""
    if "feed_info.txt" in names:
        with _rows(z, "feed_info.txt") as rows:
            info = list(rows)
        if len(info) != 1:
            raise ValueError("Invalid feed_info.txt record count")
        version = info[0].get("feed_version", "")

    with _rows(z, "agency.txt", ("agency_timezone",)) as rows:
        agency = list(rows)
    if not agency or any(a["agency_timezone"] not in {"Asia/Kolkata", "Asia/Calcutta"}
                         for a in agency):
        raise ValueError("Expected Hyderabad (Asia/Kolkata) agency timezone")

    stops = {}
    with _rows(z, "stops.txt", ("stop_id", "stop_name", "stop_lat", "stop_lon")) as rows:
        for row in rows:
            key = _id(row, "stop_id")
            val = (key, _id(row, "stop_name"),
                   _coordinate(row["stop_lat"], 90, "stop_lat"),
                   _coordinate(row["stop_lon"], 180, "stop_lon"),
                   row.get("parent_station") or None,
                   _integer(row.get("location_type"), "location_type", 0, range(5)))
            _add_unique(stops, key, val, "stop_id")
    for stop in stops.values():
        parent = stop[4]
        if parent and (parent not in stops or stops[parent][5] != 1 or parent == stop[0]):
            raise ValueError("Invalid parent station reference")

    routes = {}
    with _rows(z, "routes.txt", ("route_id",)) as rows:
        for row in rows:
            key = _id(row, "route_id")
            # Keep compatibility with indexes built from older files which
            # omitted route_type. A supplied type must identify this mode.
            code = _integer(row.get("route_type"), "route_type")
            if code is not None and code != {"bus": 3, "metro": 1}[mode]:
                raise ValueError("GTFS route type conflicts with the selected mode")
            short, long = row.get("route_short_name", ""), row.get("route_long_name", "")
            if not (short or long):
                raise ValueError(f"Route {key} has no display name")
            _add_unique(routes, key, (key, short, long), "route_id")

    calendar = {}
    if "calendar.txt" in names:
        with _rows(z, "calendar.txt", ("service_id", *DAYS, "start_date", "end_date")) as rows:
            for row in rows:
                key = _id(row, "service_id")
                start, end = _date(row["start_date"]), _date(row["end_date"])
                if start > end:
                    raise ValueError("Calendar start date is after its end date")
                val = (key, *(_required_int(row, day, {0, 1}) for day in DAYS), start, end)
                _add_unique(calendar, key, val, "service_id")

    exceptions = {}
    if "calendar_dates.txt" in names:
        with _rows(z, "calendar_dates.txt", ("service_id", "date", "exception_type")) as rows:
            for row in rows:
                key = (_id(row, "service_id"), _date(row["date"]))
                val = (*key, _required_int(row, "exception_type", {1, 2}))
                _add_unique(exceptions, key, val, "calendar exception")
    services = set(calendar) | {v[0] for v in exceptions.values() if v[2] == 1}
    if not services:
        raise ValueError("No scheduled service dates")

    trips = {}
    with _rows(z, "trips.txt", ("trip_id", "route_id", "service_id")) as rows:
        for row in rows:
            key = _id(row, "trip_id")
            route, service = _id(row, "route_id"), _id(row, "service_id")
            if route not in routes or service not in services:
                raise ValueError(f"Unknown route/service for trip {key}")
            val = (key, route, service, row.get("trip_headsign", ""),
                   _integer(row.get("direction_id"), "direction_id", allowed={0, 1}))
            _add_unique(trips, key, val, "trip_id")
    if not stops or not routes or not trips:
        raise ValueError("No stops, routes or trips in GTFS archive")
    return version, stops, routes, calendar, exceptions, trips


def _scope(z, mode, stops, trips):
    """First streaming pass: classify whole trips by stop membership."""
    inside = {sid for sid, val in stops.items() if _inside(val[2], val[3])}
    flags = {}
    with _rows(z, "stop_times.txt", ("trip_id", "stop_id", "stop_sequence",
                                    "arrival_time", "departure_time")) as rows:
        for row in rows:
            trip, stop = _id(row, "trip_id"), _id(row, "stop_id")
            if trip not in trips or stop not in stops:
                raise ValueError("Unknown trip or stop in stop_times.txt")
            flags[trip] = flags.get(trip, 0) | (1 if stop in inside else 2)
    if set(flags) != set(trips):
        raise ValueError("One or more trips lack stop-time records")
    if mode == "bus":
        retained = {tid for tid, flag in flags.items() if flag == 1}
        crossing = sum(flag == 3 for flag in flags.values())
        outside = sum(flag == 2 for flag in flags.values())
    else:
        if any(flag != 1 for flag in flags.values()) or set(stops) - inside:
            raise ValueError("Metro archive contains stops outside the Hyderabad demo area")
        retained, crossing, outside = set(trips), 0, 0
    if not retained:
        raise ValueError("No complete trips inside the Hyderabad demo area")
    return retained, crossing, outside


def _insert_times(conn, z, retained):
    """Second streaming pass: insert only retained rows, batching writes."""
    used_stops, batch = set(), []
    count = missing = 0
    sql = "INSERT INTO stop_times VALUES(?,?,?,?,?,?,?,?)"
    with _rows(z, "stop_times.txt", ("trip_id", "stop_id", "stop_sequence",
                                    "arrival_time", "departure_time")) as rows:
        for row in rows:
            trip = row["trip_id"]
            if trip not in retained:
                continue
            stop = row["stop_id"]
            arrival, departure = _seconds(row["arrival_time"]), _seconds(row["departure_time"])
            if arrival is None or departure is None:
                missing += 1
            if arrival is not None and departure is not None and departure < arrival:
                raise ValueError(f"Departure precedes arrival for trip {trip}")
            timepoint = _integer(row.get("timepoint"), "timepoint", 1, {0, 1})
            if (arrival is None or departure is None) and timepoint == 1:
                raise ValueError(f"Exact stop time missing for trip {trip}")
            batch.append((trip, _required_int(row, "stop_sequence"), stop, arrival,
                          departure, timepoint,
                          _integer(row.get("pickup_type"), "pickup_type", 0, range(4)),
                          _integer(row.get("drop_off_type"), "drop_off_type", 0, range(4))))
            used_stops.add(stop)
            count += 1
            if len(batch) == BATCH:
                conn.executemany(sql, batch)
                batch.clear()
    conn.executemany(sql, batch)
    return used_stops, count, missing


def _optional_tables(conn, z, retained, stops, all_trips, all_stops):
    names = set(z.namelist())
    frequency_rows = transfer_rows = 0
    if "frequencies.txt" in names:
        with _rows(z, "frequencies.txt", ("trip_id", "start_time", "end_time",
                                          "headway_secs")) as rows:
            for row in rows:
                trip = _id(row, "trip_id")
                if trip not in all_trips:
                    raise ValueError("Frequency row has unknown trip")
                if trip not in retained:
                    continue
                start, end = _seconds(row["start_time"]), _seconds(row["end_time"])
                headway = _required_int(row, "headway_secs")
                if start is None or end is None or start >= end or headway <= 0:
                    raise ValueError("Invalid GTFS frequency interval")
                exact = _integer(row.get("exact_times"), "exact_times", 0, {0, 1})
                conn.execute("INSERT INTO frequencies VALUES(?,?,?,?,?)",
                             (trip, start, end, headway, exact))
                frequency_rows += 1
    if "transfers.txt" in names:
        # A platform can be inside the clip while its parent is outside.
        # Preserve rules on the retained children without publishing the
        # out-of-area station as a stop or a potential boarding point.
        projected = 0
        children = {}
        for sid in sorted(stops):
            parent = all_stops[sid][4]
            if parent and parent not in stops and all_stops[sid][5] == 0:
                children.setdefault(parent, []).append(sid)
        with _rows(z, "transfers.txt", ("from_stop_id", "to_stop_id")) as rows:
            for row in rows:
                start, end = _id(row, "from_stop_id"), _id(row, "to_stop_id")
                if start not in all_stops or end not in all_stops:
                    raise ValueError("Transfer row has an unknown stop")
                origins = [start] if start in stops else children.get(start)
                destinations = [end] if end in stops else children.get(end)
                if not origins or not destinations:
                    continue
                if any(row.get(k) for k in ("from_route_id", "to_route_id",
                                              "from_trip_id", "to_trip_id")):
                    raise ValueError("Route/trip-specific transfers are not supported in v0.2")
                kind = _integer(row.get("transfer_type"), "transfer_type", 0, range(4))
                seconds = _integer(row.get("min_transfer_time"), "min_transfer_time")
                if kind == 2 and seconds is None:
                    raise ValueError("Transfer type 2 lacks minimum transfer time")
                inherited = int(start not in stops) + int(end not in stops)
                if inherited:
                    if not projected:
                        # Only clipped files need this extra annotation. A
                        # projected parent rule must not override an explicit
                        # rule for the exact retained platform pair.
                        conn.execute("ALTER TABLE transfers ADD COLUMN inherited_endpoints "
                                     "INTEGER NOT NULL DEFAULT 0")
                    projected += len(origins) * len(destinations)
                    if projected > MAX_PROJECTED_TRANSFERS:
                        raise ValueError("Clipped station transfer expansion is too large")
                if projected:
                    conn.executemany("INSERT INTO transfers VALUES(?,?,?,?,?)",
                                     ((a, b, kind, seconds, inherited) for a in origins for b in destinations))
                else:
                    conn.execute("INSERT INTO transfers VALUES(?,?,?,?)", (start, end, kind, seconds))
                transfer_rows += len(origins) * len(destinations)
    return frequency_rows, transfer_rows


def build_index(mode: str, db_path, zip_path=None) -> dict:
    """Build and atomically replace a schedule index. Existing DB survives failures.

    `zip_path` optionally points at a local GTFS archive instead of downloading
    the paired community schedule. Each mode has its own database. No archive
    or discarded statewide rows are persisted.
    """
    if mode not in {"bus", "metro"}:
        raise ValueError("mode must be bus or metro")
    target = Path(db_path).expanduser()
    if zip_path is not None and target.resolve() == Path(zip_path).expanduser().resolve():
        raise ValueError("Index destination cannot overwrite the source archive")
    raw, source = _fetch(mode, zip_path)
    digest = sha256(raw).hexdigest()
    temp = None
    try:
        with ZipFile(BytesIO(raw)) as z:
            _check_zip(z)
            version, all_stops, routes, calendar, exceptions, trips = _catalog(z, mode)
            retained, crossing, outside = _scope(z, mode, all_stops, trips)
            route_ids = {trips[tid][1] for tid in retained}
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp",
                                        dir=target.parent)
            os.close(fd)
            conn = sqlite3.connect(temp)
            try:
                conn.executescript(SCHEMA)
                with conn:
                    conn.executemany("INSERT INTO routes VALUES(?,?,?)",
                                     (r for rid, r in routes.items() if rid in route_ids))
                    conn.executemany("INSERT INTO calendar VALUES(?,?,?,?,?,?,?,?,?,?)",
                                     calendar.values())
                    conn.executemany("INSERT INTO calendar_dates VALUES(?,?,?)",
                                     exceptions.values())
                    conn.executemany("INSERT INTO trips VALUES(?,?,?,?,?)",
                                     (t for tid, t in trips.items() if tid in retained))
                    used, count, missing = _insert_times(conn, z, retained)
                    if mode == "metro":
                        used = set(all_stops)
                    else:
                        for sid in tuple(used):
                            parent = all_stops[sid][4]
                            if parent and _inside(all_stops[parent][2], all_stops[parent][3]):
                                used.add(parent)
                    conn.executemany("INSERT INTO stops VALUES(?,?,?,?,?,?)",
                                     (v if not v[4] or v[4] in used else (*v[:4], None, v[5])
                                      for sid, v in all_stops.items() if sid in used))
                    freq_count, transfer_count = _optional_tables(
                        conn, z, retained, used, trips, all_stops)
                    report = {
                        "mode": mode, "feed_version": version, "source": source,
                        "sha256": digest, "built_at": datetime.now(timezone.utc).isoformat(),
                        "coverage": ("all-stop-inside approximate Hyderabad demo bounding box"
                                     if mode == "bus" else "Hyderabad Metro schedule"),
                        "routes": len(route_ids), "stops": len(used), "trips": len(retained),
                        "stop_times": count, "excluded_trips": len(trips) - len(retained),
                        "crossing_trips": crossing, "outside_trips": outside,
                        "missing_time_rows": missing, "calendar": len(calendar),
                        "calendar_dates": len(exceptions), "frequencies": freq_count,
                        "transfers": transfer_count,
                        "indexed_stop_policy": "retained trips and parent stations",
                    }
                    conn.executemany("INSERT INTO metadata VALUES(?,?)",
                                     ((k, str(v)) for k, v in report.items()))
                conn.executescript(INDEXES)
                conn.execute("PRAGMA user_version=2")
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("New schedule index failed SQLite integrity check")
                conn.commit()
            finally:
                conn.close()
        os.replace(temp, target)
        temp = None
        return report
    except sqlite3.IntegrityError as exc:
        raise ValueError("Duplicate GTFS record or stop sequence") from exc
    finally:
        if temp is not None:
            try:
                Path(temp).unlink()
            except FileNotFoundError:
                pass


def has_schedule_tables(conn, *, require_service=True):
    """Validate the schema. Route observations can use an empty timetable."""
    required = {
        "routes": "route_id,short_name,long_name",
        "stops": "stop_id,name,lat,lon,parent_station,location_type",
        "trips": "trip_id,route_id,service_id,headsign,direction_id",
        "stop_times": "trip_id,sequence,stop_id,arrival,departure,timepoint,pickup_type,drop_off_type",
    }
    optional = {
        "calendar": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date",
        "calendar_dates": "service_id,date,exception_type",
        "frequencies": "trip_id,start_time,end_time,headway_secs,exact_times",
        "transfers": "from_stop_id,to_stop_id,transfer_type,min_transfer_time",
    }
    for table, columns in {**required, **optional}.items():
        row = conn.execute(f"SELECT {columns} FROM {table} LIMIT 1").fetchone()
        if row is None and (table == "routes" or require_service and table in required):
            return False
    return True


def open_index(db_path) -> sqlite3.Connection:
    """Open a previously built index read-only; never create an empty database."""
    path = Path(db_path).expanduser().resolve()
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=search_limits.read_timeout())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    search_limits.configure_read(conn)
    return conn


def _normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def search_stops(conn, query: str, limit=10) -> list[dict]:
    """Find stops by exact identifier, exact name, prefix, or name tokens.

    IDs are never normalized during actual routing. Multiple same-name stops
    (including interchange platforms) remain separate results.
    """
    if not isinstance(query, str):
        raise ValueError("Stop search query must be text")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("Stop search limit must be between 1 and 100")
    stripped, needle = query.strip(), _normalized(query)
    if not needle:
        return []
    fields = ("stop_id", "name", "lat", "lon", "parent_station", "location_type")
    matches = []
    for values in conn.execute("SELECT stop_id,name,lat,lon,parent_station,location_type FROM stops"):
        stop = dict(zip(fields, values))
        sid, name = stop["stop_id"], _normalized(stop["name"])
        if sid == stripped:
            score = 0
        elif name == needle:
            score = 1
        elif name.startswith(needle):
            score = 2
        elif all(token in name for token in needle.split()):
            score = 3
        elif needle in _normalized(sid):
            score = 4
        else:
            continue
        matches.append((score, 0 if stop["location_type"] == 1 else 1,
                        name, sid, stop))
    matches.sort(key=lambda row: row[:4])
    return [row[-1] for row in matches[:limit]]
