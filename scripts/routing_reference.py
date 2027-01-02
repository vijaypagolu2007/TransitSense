"""Independent read-only witnesses for the local fixed-schedule benchmark.

No production routing imports. This reference deliberately requires a feed
without headways or explicit interchange rules. Never ship generated rows.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import random
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
SEED = 103
STRATA = ("short", "long", "pin_stop", "stop_pin", "two_pins", "dense",
          "place", "nearby", "walk", "same_change", "walk_change", "deadline")
DAYS = ("2026-12-28", "2026-12-30", "2027-01-02", "2027-01-03")
HOURS = ((7, 10), (11, 14), (16, 19), (19, 22))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def point(lat, lon):
    return {"lat": lat, "lon": lon}


def pos(p):
    return p["lat"], p["lon"]


def metres(a, b):
    u, v = math.radians(a["lat"]), math.radians(b["lat"])
    z = math.sin((u-v)/2)**2 + math.cos(u)*math.cos(v)*math.sin(math.radians(a["lon"]-b["lon"])/2)**2
    return 12_742_017.6 * math.atan2(math.sqrt(z), math.sqrt(max(0, 1-z)))


def midnight(day):
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=IST)


def stamp(day, seconds):
    return (midnight(day)+timedelta(seconds=seconds)).isoformat()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sources():
    files = [Path(os.environ["TRANSITSENSE_"+kind+"_DIR"]).resolve()/name for kind, name in
             (("INDEX", "bus.sqlite3"), ("WALK", "walk.sqlite3"), ("SHAPE", "bus-shapes.sqlite3"))]
    for path in files:
        require(path.is_file() and not any(path.parent.glob(path.name+"-*")), "Use quiescent local indexes.")
    require(not files[0].with_name("metro.sqlite3").exists(), "Use the bus-only benchmark configuration.")
    return files


class Reference:
    def __init__(self, stack, basemap):
        def connect(path):
            db = stack.enter_context(closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)))
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            return db
        self.paths = sources()
        self.bus, self.walk, self.shape = map(connect, self.paths)
        self.basemap = basemap
        self.fingerprints = [digest(p) for p in [*self.paths, basemap]]
        self.meta = [dict(db.execute("SELECT key,value FROM metadata")) for db in (self.bus, self.walk, self.shape)]
        require(self.meta[0]["mode"] == self.meta[2]["mode"] == "bus" and
                self.meta[0]["sha256"] == self.meta[2]["sha256"], "Unmatched shape data")
        for table in ("frequencies", "transfers"):
            require(not self.bus.execute("SELECT 1 FROM "+table+" LIMIT 1").fetchone(),
                    "Reference supports only this fixed timetable without explicit transfer rules.")
        self.stops = {r["stop_id"]: dict(r) for r in self.bus.execute(
            "SELECT stop_id, lat, lon FROM stops s WHERE ifnull(location_type,0)=0 "
            "AND EXISTS(SELECT 1 FROM stop_times st WHERE s.stop_id=st.stop_id) ORDER BY stop_id")}
        self.services = {r["service_id"]: dict(r) for r in self.bus.execute("SELECT * FROM calendar")}
        self.exceptions = {(s, d): x for s, d, x in self.bus.execute("SELECT * FROM calendar_dates")}
        self.trips = {t: (r, s, direction) for t, r, s, direction in self.bus.execute(
            "SELECT trip_id,route_id,service_id,direction_id FROM trips ORDER BY trip_id")}
        self.random = random.Random(SEED)
        self.ids = list(self.trips)
        self.used = set()
        self.snap_cache = {}

    def active(self, trip, day):
        service = self.trips[trip][1]
        key = day.replace("-", "")
        exception = self.exceptions.get((service, key))
        if exception is not None:
            return exception == 1
        row = self.services.get(service)
        weekday = ("monday","tuesday","wednesday","thursday","friday","saturday","sunday")[date.fromisoformat(day).weekday()]
        return bool(row and row["start_date"] <= key <= row["end_date"] and row[weekday] == 1)

    def times(self, trip):
        rows = list(self.bus.execute("SELECT * FROM stop_times WHERE trip_id=? ORDER BY sequence", (trip,)))
        times = [t for r in rows for t in (r["arrival"], r["departure"]) if t is not None]
        return rows if times == sorted(times) and times and times[0] >= 0 else []

    def nodes(self, p, radius):
        y = radius/109000
        x = radius/104000
        rows = self.walk.execute("SELECT id,lat,lon FROM nodes WHERE snap=1 AND lat BETWEEN ? AND ? "
                                 "AND lon BETWEEN ? AND ? ORDER BY id",
                                 (p["lat"]-y, p["lat"]+y, p["lon"]-x, p["lon"]+x))
        for n, lat, lon in rows:
            v = point(lat, lon)
            d = metres(p, v)
            if d <= radius:
                yield d, n, v

    def snap(self, p):
        key = pos(p)
        if key not in self.snap_cache:
            self.snap_cache[key] = min(self.nodes(p, 60), default=None)
        value = self.snap_cache[key]
        return value if value and value[0] <= (30 if "stop_id" in p else 60) else None

    def neighbors(self, node):
        return self.walk.execute("SELECT dst,length_m,lat,lon FROM edges JOIN nodes ON id=dst WHERE src=?", (node,))

    def path(self, a, b, limit):
        # Dijkstra, independent of the production A* and its path verifier.
        start, end = self.snap(a), self.snap(b)
        if not start or not end or start[1] == end[1]:
            return None
        offset = start[0]+end[0]
        queue = [(0., start[1])]
        best = {start[1]: 0.}
        at = {start[1]: start[2]}
        while queue:
            cost, node = heapq.heappop(queue)
            if cost != best[node]:
                continue
            if node == end[1]:
                return math.ceil((cost+offset)/1.2)
            for dest, length, lat, lon in self.neighbors(node):
                new = cost + length
                if length <= 0 or new+offset > limit or new >= best.get(dest, math.inf):
                    continue
                v = point(lat, lon)
                if abs(metres(at[node], v) - length) > .02:
                    continue
                best[dest] = new
                at[dest] = v
                heapq.heappush(queue, (new, dest))
        return None

    def pin(self, stop, toward, low=140, high=510):
        if not self.snap(stop):
            return None
        pool = [p for d, _, p in self.nodes(stop, high) if d > low]
        self.random.shuffle(pool)
        for p in pool[:10]:
            seconds = self.path(p, stop, 1800) if toward else self.path(stop, p, 1800)
            if seconds:
                return p, seconds
        return None

    def nearby(self, p):
        ordered = sorted((metres(p, s), k) for k, s in self.stops.items()
                         if abs(s["lat"]-p["lat"]) < .018 and abs(s["lon"]-p["lon"]) < .018)
        return [(d, k) for d, k in ordered if d <= 1800]

    def placements(self):
        raw = json.loads(self.basemap.read_text(encoding="utf-8"))
        values = []
        for f in raw["features"]:
            g, props = f["geometry"], f["properties"]
            name = props.get("name", "")
            if (g["type"] == "Point" and props.get("kind") == "place" and
                    props.get("class") in {"village", "neighbourhood", "suburb", "locality", "town", "quarter"}
                    and name and name.isascii() and 3 <= len(name) <= 80):
                lon, lat = g["coordinates"][:2]
                values.append((name, point(lat, lon)))
        self.random.shuffle(values)
        return values

    def segment(self, kind, day, window):
        trip = self.random.choice(self.ids)
        if trip in self.used or not self.active(trip, day):
            return
        seq = self.times(trip)
        lo, hi = window
        starts = [i for i, r in enumerate(seq) if r["stop_id"] in self.stops and
                  r["pickup_type"] in (None, 0) and r["departure"] is not None
                  and lo*3600 <= r["departure"] < hi*3600]
        if not starts:
            return
        i = self.random.choice(starts)
        a = seq[i]
        lower, upper = {"short": (2,5), "long": (15,80)}.get(kind, (5,32))
        ends = [r for r in seq[i+lower:i+upper+1] if r["stop_id"] in self.stops and
                r["drop_off_type"] in (None, 0) and r["arrival"] is not None
                and 90 <= r["arrival"]-a["departure"] <= 7200 and a["stop_id"] != r["stop_id"]]
        if ends:
            b = self.random.choice(ends)
            dist = metres(self.stops[a["stop_id"]], self.stops[b["stop_id"]])
            if dist >= (7000 if kind == "long" else 450 if kind == "short" else 2300):
                return a, b

    def continuation(self, day, a, b, same):
        start = self.stops[b["stop_id"]]
        candidates = [(0, start["stop_id"])] if same else self.nearby(start)
        for d, key in candidates:
            if not same and not 40 < d < 440:
                continue
            duration = 0 if same else self.path(start, self.stops[key], 600)
            if duration is None:
                continue
            start_time = b["arrival"]+duration+320
            for c in self.bus.execute("SELECT * FROM stop_times WHERE stop_id=? AND departure BETWEEN ? AND ? "
                                      "AND ifnull(pickup_type,0)=0 ORDER BY departure,trip_id,sequence LIMIT 70",
                                      (key, start_time, start_time+1500)):
                tid = c["trip_id"]
                if tid in self.used or tid == a["trip_id"] or not self.active(tid, day):
                    continue
                for dest in reversed(self.times(tid)):
                    if (dest["stop_id"] not in self.stops or dest["sequence"] <= c["sequence"]
                            or dest["drop_off_type"] not in (None,0) or not dest["arrival"]
                            or not 180 <= dest["arrival"]-c["departure"] <= 3600):
                        continue
                    ids = (a["stop_id"], b["stop_id"], key, dest["stop_id"])
                    if len(set(ids)) != (3 if same else 4):
                        continue
                    if metres(self.stops[ids[0]], self.stops[ids[-1]]) < 5500:
                        continue
                    if self.bus.execute("SELECT 1 FROM stop_times a JOIN stop_times b ON a.trip_id=b.trip_id "
                                        "WHERE a.stop_id=? AND b.stop_id=? AND a.sequence<b.sequence LIMIT 1",
                                        (ids[0], ids[-1])).fetchone():
                        continue
                    return c, dest, duration

    def case(self, kind, i, places, *, day=None, window=None):
        day = day or DAYS[i]
        lo, hi = window = window or HOURS[(i+STRATA.index(kind)) % len(HOURS)]
        key = kind+"-"+str(i+1)
        collect = dict(id=key, kind=kind, split="holdout" if i == 3 else "dev",
                       window=[lo, hi], service_day=day)
        for _ in range(30000):
            extra = {}
            if kind in ("place", "walk"):
                if kind == "place":
                    require(places, "Insufficient connected place anchors")
                    query, start = places.pop()
                    extra["lookup"] = {"query": query, "include_metro": True, "limit": 8}
                else:
                    start = self.random.choice(list(self.stops.values()))
                result = self.pin(start, False, 320, 920)
                if not result:
                    continue
                end, duration = result
                witness = {"walk": duration}
                depart = (lo+1)*3600
                arrival = depart+duration
            else:
                pair = self.segment(kind, day, window)
                if not pair:
                    continue
                a, b = pair
                start, end = (self.stops[r["stop_id"]] for r in pair)
                access = egress = 0
                legs = [(a,b)]
                change = 0
                if kind in ("pin_stop", "two_pins", "dense"):
                    step = self.pin(start, True, 560, 1200) if kind == "dense" else self.pin(start, True)
                    if not step:
                        continue
                    start, access = step
                    if kind == "dense":
                        nearer = [sid for d, sid in self.nearby(start)
                                  if d < metres(start, self.stops[a["stop_id"]])]
                        eligible = [sid for sid in nearer if self.bus.execute(
                            "SELECT 1 FROM stop_times s JOIN stop_times t ON s.trip_id=t.trip_id AND t.sequence>s.sequence "
                            "WHERE s.stop_id=? AND ifnull(s.pickup_type,0)=0 AND ifnull(t.drop_off_type,0)=0 "
                            "AND t.arrival>=s.departure LIMIT 1", (sid,)).fetchone()]
                        if len(eligible) < 6:
                            continue
                        extra["nearer"] = len(eligible)
                if kind in ("two_pins", "stop_pin"):
                    step = self.pin(end, False)
                    if not step:
                        continue
                    end, egress = step
                if kind == "nearby":
                    # Use a geographically offset query and select a known indexed stop.
                    p = point(start["lat"]+.0007, start["lon"]-.0004)
                    if start["stop_id"] not in [sid for d,sid in self.nearby(p)[:9]]:
                        continue
                    extra["nearby"] = dict(p, include_walk=True, limit=10, mode="bus")
                if kind.endswith("change"):
                    onward = self.continuation(day, a, b, kind == "same_change")
                    if not onward:
                        continue
                    c, last, change = onward
                    legs.append((c,last))
                    end = self.stops[last["stop_id"]]
                depart = a["departure"]-access-180
                if not lo*3600 <= depart < hi*3600:
                    continue
                arrival = legs[-1][1]["arrival"]+egress
                witness = dict(access=access, egress=egress, change=change,
                               legs=[[x["trip_id"], x["sequence"], y["sequence"]] for x,y in legs])
                self.used.update(x["trip_id"] for x,y in legs)
            payload = dict(origin=start, destination=end, depart_at=stamp(day, depart),
                           allow_transfer=kind.endswith("change") or kind in ("two_pins", "short"))
            if kind == "deadline":
                payload["arrive_by"] = stamp(day, depart+1)
            return dict(collect, payload=payload, witness=witness, ceiling=arrival-depart, **extra)
        raise ValueError("Insufficient authorized input for "+key)

    def freeze(self):
        places = self.placements()
        rows = []
        for kind in STRATA:
            rows.extend(self.case(kind, i, places) for i in range(4))
            print("Prepared", kind, flush=True)
        require(len({(pos(c["payload"]["origin"]), pos(c["payload"]["destination"])) for c in rows}) == len(rows),
                "Repeated case endpoints")
        self.random.shuffle(rows)
        return {"seed": SEED, "inputs": self.fingerprints, "cases": rows}
