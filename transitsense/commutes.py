"""Explicit, local named commute preferences; never store raw realtime records.

These APIs validate exact stop-ID tokens syntactically; callers with a GTFS
index must also verify that the selected IDs exist in the selected mode.
Only explicit user save/forget actions may call the mutation APIs.
"""
from contextlib import contextmanager, closing
import json
import re
import sqlite3
import unicodedata
from pathlib import Path

from .live import BUS_MAX_AGE, fresh

_FIELDS = (
    "name", "mode", "origin_id", "destination_id",
    "depart_time", "arrive_by", "max_transfers",
)
_TIMES = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+/-]{0,127}")


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise ValueError("Commute name must be nonempty text of at most 100 characters")
    if any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError("Commute name may not contain control or formatting characters")
    return value.strip()


def _stop_id(value):
    # Exact GTFS IDs for the supported feeds: do not trim, normalize, or coerce.
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise ValueError("Use an exact nonempty stop ID, without whitespace")
    return value


def _local_time(value):
    if value is not None and (not isinstance(value, str) or not _TIMES.fullmatch(value)):
        raise ValueError("Commute times must be HH:MM (00:00–23:59, local India time)")
    return value


def _db_file(db_path):
    if str(db_path) == ":memory:":
        raise ValueError("Named commute memory requires a persistent database file")
    return Path(db_path)


@contextmanager
def _db(db_path):
    path = _db_file(db_path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        # New tables are isolated from the legacy journeys, obs and history tables.
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS commutes (
                name TEXT PRIMARY KEY,
                mode TEXT NOT NULL CHECK(mode IN ('bus','metro')),
                origin_id TEXT NOT NULL,
                destination_id TEXT NOT NULL CHECK(origin_id != destination_id),
                depart_time TEXT,
                arrive_by TEXT,
                max_transfers INTEGER NOT NULL CHECK(max_transfers IN (0,1))
            );
            CREATE TABLE IF NOT EXISTS commute_observations (
                name TEXT PRIMARY KEY REFERENCES commutes(name) ON DELETE CASCADE,
                checked_at INTEGER NOT NULL,
                observed_at INTEGER NOT NULL,
                summary TEXT NOT NULL
            );
        """)
        yield conn


@contextmanager
def _read_db(db_path):
    """Open an existing file read-only; never initialize or migrate on reads."""
    path = _db_file(db_path)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        yield conn


@contextmanager
def _existing_write(db_path):
    """Explicit update only, without creating/migrating an unrelated file."""
    path = _db_file(db_path)
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw",uri=True)) as conn:
        conn.row_factory=sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA secure_delete=ON')
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            yield conn


def _has_table(conn, name):
    return conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _select(conn, name):
    return conn.execute("SELECT "+','.join(_FIELDS)+" FROM commutes WHERE name=?", (name,)).fetchone()


def _profile(row):
    if row is None:return None
    try:
        result={k:row[k] for k in _FIELDS}
        if (_name(result['name'])!=result['name'] or result['mode'] not in ('bus','metro')
                or _stop_id(result['origin_id'])==_stop_id(result['destination_id'])
                or type(result['max_transfers']) is not int or result['max_transfers'] not in (0,1)):
            return None
        _local_time(result['depart_time']);_local_time(result['arrive_by'])
        return result
    except (ValueError,TypeError,KeyError,IndexError):return None


def save_commute(db_path, name, mode, origin_id, destination_id,
                 depart_time=None, arrive_by=None, max_transfers=1):
    """Save or explicitly replace a named commute; return the saved fields.

    Times are local wall-clock preferences, not dated instants. An overnight
    commute may have an arrive_by value earlier than its depart_time; the
    caller must resolve the applicable date when constructing a journey.
    """
    name = _name(name)
    if not isinstance(mode, str) or mode not in ("bus", "metro"):
        raise ValueError("Mode must be bus or metro")
    origin_id, destination_id = _stop_id(origin_id), _stop_id(destination_id)
    if origin_id == destination_id:
        raise ValueError("Commute must have distinct origin and destination stop IDs")
    depart_time, arrive_by = _local_time(depart_time), _local_time(arrive_by)
    if type(max_transfers) is not int or max_transfers not in (0, 1):
        raise ValueError("max_transfers must be integer 0 or 1")
    values = (name, mode, origin_id, destination_id,
              depart_time, arrive_by, max_transfers)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        old = _select(conn, name)
        if old is not None and tuple(old[key] for key in _FIELDS) != values:
            # An observation of different preferences is not evidence for the new trip.
            conn.execute("DELETE FROM commute_observations WHERE name=?", (name,))
        conn.execute("""
            INSERT INTO commutes
              (name,mode,origin_id,destination_id,depart_time,arrive_by,max_transfers)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET
              mode=excluded.mode, origin_id=excluded.origin_id,
              destination_id=excluded.destination_id,
              depart_time=excluded.depart_time, arrive_by=excluded.arrive_by,
              max_transfers=excluded.max_transfers
        """, values)
    return dict(zip(_FIELDS, values))


def get_commute(db_path, name):
    """Read a named commute, or None if it has not been saved."""
    name = _name(name)
    with _read_db(db_path) as conn:
        if not _has_table(conn, "commutes"):
            return None
        row = _select(conn, name)
        return _profile(row)


def list_commutes(db_path):
    """Return saved commute preferences in deterministic name order."""
    with _read_db(db_path) as conn:
        if not _has_table(conn, "commutes"):
            return []
        return [p for row in conn.execute("SELECT "+','.join(_FIELDS)+" FROM commutes ORDER BY name") if (p:=_profile(row)) is not None]


def forget_commute(db_path, name):
    """Explicitly delete a commute and associated observation, if present."""
    name = _name(name)
    with _read_db(db_path) as conn:
        if not _has_table(conn,'commutes') or _select(conn,name) is None:return False
    with _existing_write(db_path) as conn:
        if not _has_table(conn,'commutes') or _select(conn,name) is None:return False
        return conn.execute("DELETE FROM commutes WHERE name=?", (name,)).rowcount == 1


def _stored_observation(row):
    """Validate the legacy stored aggregate before exposing it to UI/model."""
    if row is None:return None
    try:
        checked,observed=row['checked_at'],row['observed_at']
        if (type(checked) is not int or type(observed) is not int or not 0<observed<=checked<2**63
                or not fresh(observed,checked,BUS_MAX_AGE) or not isinstance(row['summary'],str) or len(row['summary'])>4096):return None
        value=json.loads(row['summary'])
        if (not isinstance(value,dict) or not {'status','matched_buses'}<=set(value)
                or not set(value)<={'status','matched_buses','static_feed_version','static_route_id'}
                or value['status']!='route_observed' or type(value['matched_buses']) is not int
                or not 0<value['matched_buses']<=1_000_000):return None
        if 'static_feed_version' in value and (not isinstance(value['static_feed_version'],str) or not _VERSION.fullmatch(value['static_feed_version'])):return None
        if 'static_route_id' in value and (not isinstance(value['static_route_id'],str) or not _TOKEN.fullmatch(value['static_route_id'])):return None
        # Reconstruct explicitly and reject noncanonical duplicate-key data.
        safe={k:value[k] for k in ('status','matched_buses','static_feed_version','static_route_id') if k in value}
        def unique(pairs):
            if len({k for k,_ in pairs})!=len(pairs):raise ValueError('Duplicate stored aggregate field')
            return dict(pairs)
        json.loads(row['summary'],object_pairs_hook=unique)
        return {'checked_at':checked,'observed_at':observed,'summary':safe}
    except (ValueError,TypeError,KeyError,IndexError,OverflowError):return None


def get_commute_observation(db_path, name):
    """Read the last trustworthy aggregate, not a current service guarantee."""
    name = _name(name)
    with _read_db(db_path) as conn:
        if not _has_table(conn, "commute_observations") or not _has_table(conn,'commutes'):
            return None
        profile=_profile(_select(conn,name))
        if profile is None or profile['mode']!='bus':return None
        row = conn.execute("""
            SELECT checked_at,observed_at,summary
              FROM commute_observations WHERE name=?
        """, (name,)).fetchone()
        return _stored_observation(row)


def record_commute_observation(db_path, name, summary, checked_at):
    """Persist the latest trustworthy bus aggregate, if no older/equal feed replaces it.

    The caller must supply a fresh route_observed report with positive integer
    matched_buses and feed_timestamp. Only the status, count and optional
    static feed version/GTFS route scope are stored. No positions, notice
    text, stop IDs, live trip/vehicle IDs, or estimated arrivals are retained.
    Explicit new records should provide both static_feed_version and
    static_route_id to make comparisons meaningful; older records may lack them.
    checked_at is the observation wall-clock Unix timestamp in seconds.
    """
    name = _name(name)
    if type(checked_at) is not int or not 0 < checked_at < 2**63:
        raise ValueError("checked_at must be a positive integer Unix timestamp")
    skip = {"changed": False, "note": "Unverified observation ignored."}
    if not isinstance(summary, dict) or summary.get("status") != "route_observed":
        return skip
    count = summary.get("matched_buses")
    observed_at = summary.get("feed_timestamp")
    if (type(count) is not int or not 0 < count <= 1_000_000 or
            type(observed_at) is not int or not 0 < observed_at <= checked_at or
            not fresh(observed_at, checked_at, BUS_MAX_AGE)):
        return skip
    value = {"status": "route_observed", "matched_buses": count}
    version = summary.get("static_feed_version")
    if isinstance(version, str) and _VERSION.fullmatch(version):
        value["static_feed_version"] = version
    route_id = summary.get("static_route_id")
    if route_id is not None:
        if not isinstance(route_id, str) or not _TOKEN.fullmatch(route_id):
            return skip
        value["static_route_id"] = route_id
    with _read_db(db_path) as conn:
        if not _has_table(conn,'commutes') or not _has_table(conn,'commute_observations'):return skip
        profile=_profile(_select(conn,name))
        if profile is None or profile['mode']!='bus':return skip
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
    with _existing_write(db_path) as conn:
        if not _has_table(conn,'commutes') or not _has_table(conn,'commute_observations'):return skip
        commute = _profile(_select(conn, name))
        if commute is None or commute["mode"] != "bus":
            return skip
        old = conn.execute("""
            SELECT checked_at,observed_at,summary
              FROM commute_observations WHERE name=?
        """, (name,)).fetchone()
        if (old is not None and type(old['checked_at']) is int and type(old['observed_at']) is int
                and (checked_at <= old["checked_at"] or observed_at <= old["observed_at"])):
            return {"changed": False, "note": "Older or repeated observation ignored."}
        old_verified=_stored_observation(old)
        previous=old_verified['summary'] if old_verified else None
        scope_changed = previous is not None and any(
            previous.get(field) != value.get(field)
            for field in ("static_route_id", "static_feed_version")
        )
        changed = previous is None or value != previous
        conn.execute("""
            INSERT INTO commute_observations(name,checked_at,observed_at,summary)
            VALUES(?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET checked_at=excluded.checked_at,
              observed_at=excluded.observed_at,summary=excluded.summary
        """, (name, checked_at, observed_at, encoded))
        return {"changed": changed, "scope_changed": scope_changed,
                "note": ("Observation scope changed; counts are not comparable."
                         if scope_changed else
                         "Derived summary changed." if changed else "No summary change.")}
