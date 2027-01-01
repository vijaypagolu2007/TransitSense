"""Optional static GTFS route shapes; separate, version-matched read-only sidecar.

No online geocoding, guessed streets, or live location storage. The source's
scheduled polyline is clipped to the exact indexed leg only when all ordered
stops align to it. Otherwise the caller must keep the honest schematic.
"""
from __future__ import annotations
import bisect
import math
import os
import sqlite3
import struct
import tempfile
from collections import defaultdict
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from . import USER_AGENT, search_limits
from urllib.request import Request, urlopen
from zipfile import ZipFile

from .gtfs import _fetch, _check_zip, _rows, open_index, MAX_ZIP
from .catalog import BUS_STATIC, METRO_STATIC
from .map_geometry import valid_coords, leg_geometry

FORMAT = "1"
MAX_VERTICES = 12_000
MAX_TRIP_STOPS = 256
TOLERANCE_M = 100.0
# Total additional wall time for optional matched shapes on already ranked
# journeys, shared across all legs. Never used for routing or SQLite waits.
OUTPUT_GRACE_SECONDS = .5
NOTE = ("Source GTFS scheduled shape, clipped along the published polyline to the indexed ordered stops; "
        "not a surveyed road/track guarantee, walking directions, current detour, or live position.")
_SOURCES = {"bus": BUS_STATIC, "metro": METRO_STATIC}

# Publisher HEAD evolves. These immutable public Git commits were independently
# byte-verified against the original v0.2 index archives. Never use an
# arbitrary URL read from a local index, or associate a pin with another SHA.
_PINNED_ARCHIVES = {
    ("bus", "11b1164914ad1d6480df7911d68a04f05e9e16788ab048547feb38343edc0c9c"):
        "https://raw.githubusercontent.com/reclaimchennai/India_GTFS/7058d8a6e6f339d50e9b4d04c1ee1d77c48ba0fc/telangana/tgsrtc.zip",
    ("metro", "4a4ed2b3971d9c6ab63d2d851c04da77ba073380847272ce909b4c14d86fa2d8"):
        "https://raw.githubusercontent.com/reclaimchennai/India_GTFS/247d114d32f7fb19abf8d1f2ef354f28ca7ee52a/telangana/hyderabad/metro.zip",
}
_LOCAL_ARCHIVE = "Local GTFS archive"
_UNRECORDED_ARCHIVE = "Unrecorded archive source"


def _fetch_shape_archive(mode, expected_sha, zip_path):
    """Choose only an approved source and verify exact bytes before parsing.

    Explicit local archives never trigger a network fallback. For known
    historical hashes, fetching the exact immutable commit avoids downloading
    publisher HEAD that no longer matches the index.
    """
    if not isinstance(expected_sha, str) or len(expected_sha) != 64 or any(
            c not in "0123456789abcdef" for c in expected_sha):
        raise ValueError("Static index has no valid GTFS archive hash.")
    pinned = _PINNED_ARCHIVES.get((mode, expected_sha)) if zip_path is None else None
    if pinned:
        req = Request(pinned, headers={"User-Agent":USER_AGENT})
        with urlopen(req, timeout=60) as response:
            raw = response.read(MAX_ZIP + 1)
        if not raw or len(raw) > MAX_ZIP:
            raise ValueError("Empty or oversized GTFS archive")
        archive_source = pinned
    else:
        raw, _ignored_source = _fetch(mode, zip_path)
        archive_source = _LOCAL_ARCHIVE if zip_path is not None else _SOURCES[mode]
    digest = sha256(raw).hexdigest()
    if digest != expected_sha:
        raise ValueError("GTFS archive hash does not match the indexed schedule; retain schematic or build a matching schedule index first.")
    return raw, digest, archive_source


def _metadata(conn):
    return dict(conn.execute("SELECT key,value FROM metadata"))


def build_shape_index(mode, index_dir, shape_dir, zip_path=None):
    """Build a separate sidecar from the archive that exactly matches the index.

    Existing static database is never changed, and a failed or mismatched build
    never replaces a good existing sidecar. Only indexed trip IDs are retained.
    """
    if mode not in _SOURCES:
        raise ValueError("Unsupported GTFS mode")
    with closing(open_index(Path(index_dir) / (mode + ".sqlite3"))) as index:
        meta = _metadata(index)
        if meta.get("mode") != mode:
            raise ValueError("Static index mode mismatch")
        trips = dict(index.execute("SELECT trip_id,route_id FROM trips"))
    raw, digest, archive_source = _fetch_shape_archive(mode, meta.get("sha256"), zip_path)
    mappings = {}
    with ZipFile(BytesIO(raw)) as z:
        _check_zip(z)
        if "shapes.txt" not in z.namelist():
            raise ValueError("The exact GTFS archive has no published shapes.")
        with _rows(z, "trips.txt", ("trip_id", "route_id", "shape_id")) as rows:
            for row in rows:
                tid = row["trip_id"]
                if tid not in trips or not row["shape_id"]:
                    continue
                if row["route_id"] != trips[tid] or tid in mappings:
                    raise ValueError("Inconsistent GTFS trip-to-shape mapping")
                mappings[tid] = row["shape_id"]
        desired = set(mappings.values())
        shapes = defaultdict(list)
        bad = set()
        with _rows(z, "shapes.txt", ("shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence")) as rows:
            for row in rows:
                sid = row["shape_id"]
                if sid not in desired or sid in bad:
                    continue
                try:
                    lat, lon = float(row["shape_pt_lat"]), float(row["shape_pt_lon"])
                    seq = int(row["shape_pt_sequence"])
                    if not valid_coords(lat, lon) or seq < 0 or len(shapes[sid]) >= MAX_VERTICES:
                        raise ValueError
                except (ValueError, TypeError, OverflowError):
                    bad.add(sid)
                    shapes.pop(sid, None)
                    continue
                shapes[sid].append((seq, lat, lon))
    # Preserve original precision and direction; compact binary geometry, stored
    # once per published shape regardless of how many trips share it.
    accepted = {}
    for sid, points in shapes.items():
        points.sort()
        if len(points) < 2 or any(a[0] == b[0] for a, b in zip(points, points[1:])):
            continue
        coords = [(lat, lon) for _, lat, lon in points]
        if not any(p != coords[0] for p in coords[1:]):
            continue
        accepted[sid] = b"".join(struct.pack("<dd", *p) for p in coords)
    if not accepted:
        raise ValueError("No usable published shapes for retained trips; schematic remains available.")
    dest = Path(shape_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / (mode + "-shapes.sqlite3")
    fd, temporary = tempfile.mkstemp(prefix=mode + "-shapes-", suffix=".tmp", dir=dest)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temporary)) as conn, conn:
            conn.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE shapes(shape_id TEXT PRIMARY KEY,vertices BLOB NOT NULL);
            CREATE TABLE trip_shapes(trip_id TEXT PRIMARY KEY,shape_id TEXT NOT NULL REFERENCES shapes(shape_id));
            """)
            recorded = {"format":FORMAT, "mode":mode, "source":meta.get("source", ""),
                        "feed_version":meta.get("feed_version", ""), "sha256":digest,
                        "publisher_source":_SOURCES[mode], "archive_source":archive_source}
            conn.executemany("INSERT INTO metadata VALUES (?,?)", recorded.items())
            conn.executemany("INSERT INTO shapes VALUES (?,?)", accepted.items())
            retained = [(tid, sid) for tid, sid in mappings.items() if sid in accepted]
            conn.executemany("INSERT INTO trip_shapes VALUES (?,?)", retained)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return {"mode":mode,"path":str(target),"static_sha256":digest,"feed_version":meta.get("feed_version",""),
            "source":meta.get("source") if meta.get("source")==_SOURCES[mode] else "Local GTFS index",
            "publisher_source":_SOURCES[mode],"archive_source":archive_source,
            "shapes":len(accepted),"shape_trips":len(retained),"indexed_trips":len(trips),
            "bytes":target.stat().st_size}


def _local_xy(lat, lon, ref_lat, ref_lon):
    return (111_195.0 * math.cos(math.radians(ref_lat)) * (lon-ref_lon),
            111_195.0 * (lat-ref_lat))


def _alignment(shape, stops):
    """Project all stops onto the shape in travel order, not independently.

    Candidates are interpolations on actual published segments. Dynamic
    programming selects the least squared-error monotonic chain, including
    full-trip endpoints. A near-tie materially different in path position is
    rejected conservatively rather than silently selecting a loop branch.
    """
    if not 2 <= len(stops) <= MAX_TRIP_STOPS or not 2 <= len(shape) <= MAX_VERTICES:
        return None
    rlat, rlon = stops[0]
    xy = [_local_xy(lat, lon, rlat, rlon) for lat, lon in shape]
    distances = [0.0]
    for a,b in zip(xy,xy[1:]):
        distances.append(distances[-1] + math.hypot(b[0]-a[0],b[1]-a[1]))
    length = distances[-1]
    if length < 1.0:
        return None
    candidates = []
    for k, (lat, lon) in enumerate(stops):
        if search_limits.shapes_stopped():
            return None
        px, py = _local_xy(lat, lon, rlat, rlon)
        # A segment wholly outside one side of the tolerance square cannot
        # have an eligible projection. Keep crossings even if both ends lie
        # outside. Only the exact projection below decides eligibility.
        radius = TOLERANCE_M + 1e-7
        left, right = px - radius, px + radius
        low, high = py - radius, py + radius
        opts = []
        for i, (a,b) in enumerate(zip(xy, xy[1:])):
            if ((a[0] < left and b[0] < left) or (a[0] > right and b[0] > right)
                    or (a[1] < low and b[1] < low) or (a[1] > high and b[1] > high)):
                continue
            dx,dy = b[0]-a[0], b[1]-a[1]
            norm = dx*dx+dy*dy
            if norm < 1e-12:
                continue
            t = max(0., min(1., ((px-a[0])*dx+(py-a[1])*dy)/norm))
            err = math.hypot(px-a[0]-t*dx,py-a[1]-t*dy)
            along = distances[i] + t*(distances[i+1]-distances[i])
            if err > TOLERANCE_M:
                continue
            if (k == 0 and along > TOLERANCE_M*2) or (k == len(stops)-1 and length-along > TOLERANCE_M*2):
                continue
            # Consecutive segments often produce identical vertex projections.
            if opts and abs(opts[-1][0]-along) < 1e-7:
                continue
            opts.append((along,err,i,t))
        if not opts:
            return None
        candidates.append(opts)
    # Keep an optimal prefix for each candidate with binary-search cutoff;
    # allow colocated stops to have equal projection, otherwise enforce order.
    costs = [v[1]**2 for v in candidates[0]]
    parents = []
    for k in range(1,len(candidates)):
        if search_limits.shapes_stopped():
            return None
        prev = candidates[k-1]
        x0,y0 = _local_xy(*stops[k-1],rlat,rlon)
        x1,y1 = _local_xy(*stops[k],rlat,rlon)
        advance = 0.0 if math.hypot(x1-x0,y1-y0) < 3.0 else 1.0
        alongs = [v[0] for v in prev]
        best, pref = -1, []
        for i,value in enumerate(costs):
            if math.isfinite(value) and (best<0 or value < costs[best]):
                best = i
            pref.append(best)
        new, relation = [], []
        for c in candidates[k]:
            j = bisect.bisect_right(alongs,c[0]-advance+1e-8)-1
            chosen = pref[j] if j>=0 else -1
            relation.append(chosen)
            new.append(costs[chosen]+c[1]**2 if chosen >=0 else math.inf)
        if not any(math.isfinite(v) for v in new):
            return None
        parents.append(relation)
        costs=new
    best=min(range(len(costs)),key=costs.__getitem__)
    chosen=[best]
    for rel in reversed(parents):
        chosen.append(rel[chosen[-1]])
    result=[candidates[i][j] for i,j in enumerate(reversed(chosen))]
    if result[-1][0]-result[0][0] < 1.0:
        return None
    # Reject viable, comparably close alternative stop projections that are
    # materially elsewhere along the path and compatible with adjacent matched
    # stops; this avoids wrong loop branches in the absence of distances.
    for k,(best,options) in enumerate(zip(result,candidates)):
        lo=result[k-1][0] if k else 0.
        hi=result[k+1][0] if k+1<len(result) else length
        if any(lo <= c[0] <= hi and abs(c[0]-best[0])>200 and c[1] <= best[1]+5 for c in options):
            return None
    return result


def _clip(shape, begin, end):
    def at(match):
        _,_,i,t=match
        a,b=shape[i],shape[i+1]
        return (a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1]))
    coords=[at(begin), *shape[begin[2]+1:end[2]+1], at(end)]
    unique=[]
    for p in coords:
        if not unique or p != unique[-1]:
            unique.append(p)
    if len(unique) < 2:
        return None
    return [{"lat":lat,"lon":lon} for lat,lon in unique]


def load_shape_geometry(conn, leg, schematic, shape_dir):
    """Return GTFS geometry only with matching static evidence and exact stops."""
    path = None
    try:
        # Require caller's schematic to be the authentic indexed exact leg.
        if not schematic or schematic != leg_geometry(conn,leg):
            return None
        meta = _metadata(conn)
        mode=meta.get("mode")
        if mode not in _SOURCES or not meta.get("sha256"):
            return None
        path=(Path(shape_dir).expanduser()/(mode+"-shapes.sqlite3")).resolve()
        if search_limits.skip_shapes(path) or not path.is_file():
            return None
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True,
                                     timeout=search_limits.read_timeout())) as db:
            db.execute("PRAGMA query_only=ON")
            recorded=_metadata(db)
            if (recorded.get("format")!=FORMAT or recorded.get("publisher_source")!=_SOURCES[mode]
                    or any(recorded.get(k)!=meta.get(k) for k in ("mode","source","feed_version","sha256"))):
                return None
            archive_source = recorded.get("archive_source", _UNRECORDED_ARCHIVE)
            allowed_sources = {_SOURCES[mode], _LOCAL_ARCHIVE, _UNRECORDED_ARCHIVE}
            pinned_source = _PINNED_ARCHIVES.get((mode, meta["sha256"]))
            if pinned_source:
                allowed_sources.add(pinned_source)
            if archive_source not in allowed_sources:
                return None
            row=db.execute("SELECT s.shape_id,s.vertices FROM trip_shapes t JOIN shapes s ON s.shape_id=t.shape_id "
                           "WHERE t.trip_id=? AND length(s.vertices) BETWEEN 32 AND ?",(leg["trip_id"],MAX_VERTICES*16)).fetchone()
        if not row or not isinstance(row[1],bytes) or len(row[1])%16:
            return None
        shape=list(struct.iter_unpack("<dd",row[1]))
        if any(not valid_coords(*point) for point in shape):
            return None
        all_stops=list(conn.execute("SELECT st.sequence,s.lat,s.lon FROM stop_times st LEFT JOIN stops s ON s.stop_id=st.stop_id "
                                    "WHERE st.trip_id=? ORDER BY st.sequence LIMIT ?",(leg["trip_id"],MAX_TRIP_STOPS+1)))
        if not 2<=len(all_stops)<=MAX_TRIP_STOPS or any(not valid_coords(v[1],v[2]) for v in all_stops):
            return None
        # Validate complete ordered trip; matching a partial stop pair alone can
        # accidentally select the return leg of a looping route.
        aligned=_alignment(shape,[(v[1],v[2]) for v in all_stops])
        if not aligned:
            return None
        lookup={v[0]:i for i,v in enumerate(all_stops)}
        begin,end=lookup[leg["from_sequence"]],lookup[leg["to_sequence"]]
        if aligned[end][0]-aligned[begin][0]<1.0:
            return None
        route=_clip(shape,aligned[begin],aligned[end])
        if not route:
            return None
        return {"type":"gtfs_shape","points":schematic["points"],"path":route,"note":NOTE,
                "distance_m":round(aligned[end][0]-aligned[begin][0]),
                "evidence":{"shape_id":row[0],"source":meta["source"] if meta["source"]==_SOURCES[mode] else "Local GTFS index","feed_version":meta["feed_version"],
                            "sha256":meta["sha256"],"max_stop_alignment_m":round(max(v[1] for v in aligned),2),
                            "alignment_scope":"complete_ordered_trip","publisher_source":_SOURCES[mode],
                            "archive_source":archive_source}}
    except sqlite3.OperationalError:
        if path is not None:
            search_limits.skip_shapes(path, failed=True)
        return None
    except (OSError, sqlite3.Error, ValueError, TypeError, IndexError, KeyError, OverflowError):
        return None
