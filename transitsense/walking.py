"""Local, conservative pedestrian routing on the original OSM node graph.

Only actual consecutive nodes of eligible published OSM ways become edges.
No coordinate intersection, road snapping across barriers, or fabricated route
segments; proximity-to-network gaps are separate, unverified endpoint offsets.
Runtime dependency: Python standard library only. pyosmium is used by the
optional offline graph builder, not by the app.
"""
from __future__ import annotations
import heapq
import math
import os
import re
import sqlite3
from datetime import datetime
from contextlib import closing
from functools import cached_property
from pathlib import Path
from threading import local
from . import search_limits


class _WalkLimit(Exception):
    """A work limit or interrupted read is not a graph disconnection."""

FORMAT="1"
BBOX=(78.2,17.2,78.7,17.7)
SOURCE="https://download.openstreetmap.fr/extracts/asia/india/telangana-latest.osm.pbf"
SNAPSHOT="2026-12-25T00:37:47Z"
SOURCE_SHA256="eea9e0b690bbc978210bc7cbab2341df566c94884efc6db2658e782e0fa542d3"
LICENSE_URL="https://opendatacommons.org/licenses/odbl/1-0/"
ATTRIBUTION="© OpenStreetMap contributors"
MAX_SNAP_M=60
MAX_DISTANCE_M=5000
MAX_VISITED=70_000
MAX_PATH_POINTS=4096
WALK_MPS=1.2
NOTE=("Estimated walking along connected mapped OSM ways only. Endpoint snap offsets are straight-line gaps, "
      "not verified walking connections; arrival/entrance access, crossings, sidewalk condition, "
      "wheelchair accessibility and current closures are not verified.")

POSITIVE={"yes","designated","permissive","public","official"}
GENERAL={"footway","pedestrian","path","steps","living_street","residential","unclassified","service","tertiary","tertiary_link","road","track"}
MAJOR={"primary","primary_link","secondary","secondary_link","trunk","trunk_link"}
PASSABLE_BARRIERS={"bollard","cycle_barrier","kissing_gate","entrance","stile","swing_gate"}
SCHEMA="""
CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE nodes(id INTEGER PRIMARY KEY,lat REAL NOT NULL,lon REAL NOT NULL,snap INTEGER NOT NULL);
CREATE TABLE edges(src INTEGER NOT NULL,dst INTEGER NOT NULL,length_m REAL NOT NULL,PRIMARY KEY(src,dst)) WITHOUT ROWID;
"""


def _inside(lat,lon):
    return (type(lat) in (int,float) and type(lon) in (int,float)
            and math.isfinite(lat) and math.isfinite(lon)
            and BBOX[0]<=lon<=BBOX[2] and BBOX[1]<=lat<=BBOX[3])


def distance_m(a,b):
    lat1,lon1=map(math.radians,a);lat2,lon2=map(math.radians,b)
    h=math.sin((lat2-lat1)/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 6371008.8*2*math.asin(math.sqrt(min(1,max(0,h))))


def _permission(tags):
    """A specific pedestrian permission takes precedence over generic access."""
    if any(tags.get(k) for k in ("access:conditional","foot:conditional","foot:forward:conditional",
                                  "foot:backward:conditional","oneway:foot:conditional",
                                  "access:forward:conditional","access:backward:conditional",
                                  "conveying:conditional")):
        return False
    foot=tags.get("foot")
    if foot:
        return foot in POSITIVE
    access=tags.get("access")
    return not access or access in POSITIVE


def node_passable(tags):
    if not _permission(tags) or tags.get("ford") in POSITIVE or tags.get("highway")=="ford":
        return False
    if tags.get("locked") not in (None,"","no"):
        return False
    barrier=tags.get("barrier")
    # Fences/walls and generic gates are not assumed publicly passable.
    if barrier and barrier not in ("no",*PASSABLE_BARRIERS):
        return barrier in ("gate","lift_gate") and tags.get("foot") in POSITIVE
    if barrier=="swing_gate" and tags.get("foot") not in POSITIVE:
        return False
    return True


def way_policy(tags):
    """Return (forward, backward, ground_snap), or None if excluded.

    Ordinary low-speed mapped streets may be candidates without a sidewalk
    survey. Arterial/trunk roads require positive foot permission or mapped
    sidewalk presence. Motorway and motorway_link are never routed.
    """
    highway=tags.get("highway")
    if not highway or highway in ("motorway","motorway_link") or not _permission(tags):
        return None
    if tags.get("area")=="yes" or tags.get("ford") in POSITIVE or tags.get("smoothness")=="impassable":
        return None
    sidewalk=tags.get("sidewalk","")
    mapped_sidewalk=(sidewalk in ("yes","both","left","right") or
                     any(tags.get(k) in POSITIVE for k in ("sidewalk:left","sidewalk:right","sidewalk:both")))
    explicit=tags.get("foot") in POSITIVE
    if highway in MAJOR:
        if not (explicit or mapped_sidewalk):
            return None
        if sidewalk=="separate" and not explicit:
            return None
    elif highway=="cycleway":
        if not explicit:
            return None
    elif highway not in GENERAL:
        return None
    if highway in ("service","road","track") and tags.get("service") in ("driveway","parking_aisle") and not explicit:
        return None
    def permitted(direction):
        # A foot-specific direction wins over generic access. Never use an
        # unknown value as implicit permission to travel in that direction.
        value = tags.get("foot:"+direction) or tags.get("foot") or tags.get("access:"+direction)
        return not value or value in POSITIVE
    fwd, rev = permitted("forward"), permitted("backward")
    conveying = tags.get("conveying")
    if conveying == "forward":rev=False
    elif conveying == "backward":fwd=False
    elif conveying not in (None,"","no"):return None
    one=tags.get("oneway:foot")
    if one in ("yes","1","true"):rev=False
    elif one in ("-1","reverse"):fwd=False
    elif one not in (None,"","no","0","false"):return None
    if not fwd and not rev:return None
    ground=(tags.get("bridge") in (None,"","no") and tags.get("tunnel") in (None,"","no")
            and tags.get("layer") in (None,"","0") and tags.get("level") in (None,"","0"))
    return fwd,rev,ground


class GraphWriter:
    """Batch writes of original coordinates, node identity and permitted edges."""
    def __init__(self,conn):
        self.conn=conn;self.vertices={};self.edges=[];self.ways=0

    def add_way(self, points, tags, blocked):
        policy=way_policy(tags)
        if not policy:return
        forward,backward,ground=policy
        prior=None; added=False
        for p in points:
            nid,lat,lon=p
            if nid in blocked or not _inside(lat,lon):
                prior=None
                continue
            if prior is not None and prior[0]!=nid:
                plen=distance_m((prior[1],prior[2]),(lat,lon))
                # Reject nonsensically long incomplete geometry, zero-length
                # duplicate coordinates, unsupported snap onto these segments.
                if .01<=plen<=5000:
                    for row in (prior,p):
                        old=self.vertices.get(row[0])
                        self.vertices[row[0]]=(*row[1:],max(int(ground),old[2] if old else 0))
                    if forward:self.edges.append((prior[0],nid,plen))
                    if backward:self.edges.append((nid,prior[0],plen))
                    added=True
            prior=p
        if added:self.ways+=1
        if len(self.edges)>=20_000:self.flush()

    def flush(self):
        self.conn.executemany("INSERT INTO nodes VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET snap=max(snap,excluded.snap)",
                              ((nid,*coords) for nid,coords in self.vertices.items()))
        self.conn.executemany("INSERT OR IGNORE INTO edges VALUES(?,?,?)",self.edges)
        self.vertices.clear();self.edges.clear()


def _base_metadata():
    return {"format":FORMAT,"source":SOURCE,"snapshot":SNAPSHOT,"sha256":SOURCE_SHA256,
            "attribution":ATTRIBUTION,"license_url":LICENSE_URL,
            "algorithm":"osm_node_graph_v1", "profile":"conservative_pedestrian"}


def _valid_metadata(meta):
    if meta.get("direction_policy", "1") not in ("1","2"):
        return False
    fixed=_base_metadata()
    if any(meta.get(k)!=v for k,v in fixed.items() if k not in ("snapshot","sha256")):
        return False
    digest=meta.get("sha256","")
    if not re.fullmatch(r"[0-9a-f]{64}",digest):
        return False
    if digest==SOURCE_SHA256:
        return meta.get("snapshot")==SNAPSHOT
    # An explicit refresh records the exact official response hash and
    # timestamp basis. This is source provenance, not a freshness guarantee.
    if meta.get("snapshot_basis") not in ("server_last_modified","retrieval_time_not_source_age"):
        return False
    try:
        snap=datetime.fromisoformat(meta["snapshot"].replace("Z","+00:00"))
        ret=datetime.fromisoformat(meta["retrieved_at"].replace("Z","+00:00"))
        return snap.tzinfo is not None and ret.tzinfo is not None and snap<=ret
    except (ValueError,TypeError,KeyError):
        return False


def _finish_graph(conn,writer,metadata):
    writer.flush()
    metadata = {**metadata, "direction_policy": "2"}
    conn.executemany("INSERT INTO metadata VALUES (?,?)", metadata.items())
    conn.execute("CREATE INDEX nodes_snap_lat ON nodes(snap,lat,lon)")
    counts={"nodes":conn.execute("SELECT count(*) FROM nodes").fetchone()[0],
            "directed_edges":conn.execute("SELECT count(*) FROM edges").fetchone()[0],
            "ways":writer.ways}
    if not counts["nodes"] or not counts["directed_edges"]:
        raise ValueError("No eligible OSM walking topology in coverage")
    return counts


def _build_graph_from_records(nodes,ways,target,metadata=None):
    """Small deterministic fixtures/testing helper using exact synthetic node IDs."""
    coordinates={};blocked=set()
    for nid,lat,lon,tags in nodes:
        coordinates[nid]=(nid,lat,lon)
        if not node_passable(tags):blocked.add(nid)
    with closing(sqlite3.connect(target)) as conn,conn:
        conn.executescript(SCHEMA);writer=GraphWriter(conn)
        for refs,tags in ways:
            writer.add_way((coordinates.get(nid,(nid,None,None)) for nid in refs),tags,blocked)
        return _finish_graph(conn,writer,metadata or _base_metadata())


class WalkingGraph:
    """Read-only graph instance; no current position or route history persisted."""
    direction_policy = None

    @cached_property
    def _request(self):
        # Alternate read-only graph backends can supply their own _open()
        # without initializing a filesystem path or sharing diagnostics.
        return local()

    def __init__(self,graph_dir=None):
        self.graph_dir=Path(graph_dir if graph_dir is not None else os.environ.get("TRANSITSENSE_WALK_DIR",".transitsense/walk")).expanduser()
        self.path=self.graph_dir/"walk.sqlite3"
        self.available=False
        try:
            with self._open() as conn:
                meta=dict(conn.execute("SELECT key,value FROM metadata"))
                if not _valid_metadata(meta):
                    return
                conn.execute("SELECT id,lat,lon,snap FROM nodes LIMIT 1").fetchone()
                conn.execute("SELECT src,dst,length_m FROM edges LIMIT 1").fetchone()
                self.direction_policy = meta.get("direction_policy", "1")
                self.available=True
        except (sqlite3.Error,OSError,ValueError):
            pass

    @property
    def last_limit(self):
        return getattr(self._request, "limit", None)

    def source_digest(self):
        """Return only the digest of the currently validated read-only source."""
        with self._open() as conn:
            meta=dict(conn.execute("SELECT key,value FROM metadata"))
            if not _valid_metadata(meta):
                raise ValueError("Walking provenance invalid")
            return meta["sha256"]

    def _open(self):
        if not self.path.is_file():raise OSError("Walking sidecar unavailable")
        conn=sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro",uri=True,timeout=search_limits.read_timeout())
        conn.execute("PRAGMA query_only=ON")
        # A path search reads many adjacency lists. Hold one read snapshot
        # until closing instead of reacquiring SQLite's lock for every node.
        conn.execute("BEGIN")
        return closing(conn)

    @staticmethod
    def _snap(conn,lat,lon,max_snap_m):
        dy=(max_snap_m+1)/110_500
        dx=dy/max(.1,math.cos(math.radians(lat)))
        rows=conn.execute("SELECT id,lat,lon FROM nodes WHERE snap=1 AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                          (lat-dy,lat+dy,lon-dx,lon+dx))
        best=None
        for nid,slat,slon in rows:
            if not _inside(slat,slon):continue
            gap=distance_m((lat,lon),(slat,slon))
            if gap<=max_snap_m and (best is None or (gap,nid)<(best[0],best[1])):
                best=(gap,nid,slat,slon)
        return best

    @staticmethod
    def _search(conn,start,end,budget):
        _,source,slat,slon=start;_,target,tlat,tlon=end
        if source==target:return None
        coords={source:(slat,slon),target:(tlat,tlon)}
        if distance_m(coords[source],coords[target])>budget:return None
        best={source:0.};parents={};visited=0
        heap=[(distance_m(coords[source],coords[target]),0.,source)]
        while heap:
            _,cost,node=heapq.heappop(heap)
            if cost!=best.get(node):continue
            if cost>budget:return None
            visited+=1
            if visited>MAX_VISITED:
                raise _WalkLimit("graph_visit_cap")
            if visited % 128 == 1 and search_limits.stopped():
                raise _WalkLimit(search_limits.stopped())
            if node==target:
                result=[node]
                while node!=source:
                    node=parents[node];result.append(node)
                    if len(result)>MAX_PATH_POINTS:
                        raise _WalkLimit("graph_path_cap")
                result.reverse()
                return cost,[{"lat":coords[n][0],"lon":coords[n][1]} for n in result]
            for nid,length,lat,lon in conn.execute(
                "SELECT e.dst,e.length_m,n.lat,n.lon FROM edges e JOIN nodes n ON n.id=e.dst WHERE e.src=?",(node,)):
                if not _inside(lat,lon) or not isinstance(length,(int,float)) or not math.isfinite(length) or length<=0:continue
                # A damaged sidecar with impossible edge lengths must not
                # defeat the routing distance heuristic or produce shortcuts.
                real=distance_m(coords[node],(lat,lon))
                if abs(length-real)>.02 or real>5000:continue
                new=cost+length
                h=distance_m((lat,lon),coords[target])
                if new+h>budget or new>=best.get(nid,math.inf):continue
                best[nid]=new;parents[nid]=node;coords[nid]=(lat,lon)
                heapq.heappush(heap,(new+h,new,nid))
        return None

    def route(self,origin,destination,max_distance_m=2000,max_snap_m=MAX_SNAP_M):
        self._request.limit = None
        if not self.available or not isinstance(origin,dict) or not isinstance(destination,dict):
            return None
        a=(origin.get("lat"),origin.get("lon"));b=(destination.get("lat"),destination.get("lon"))
        if type(max_snap_m) not in (int,float) or not math.isfinite(max_snap_m) or not 0<=max_snap_m<=MAX_SNAP_M:
            return None
        if not (_inside(*a) and _inside(*b)) or type(max_distance_m) not in (int,float) or not math.isfinite(max_distance_m) or not 0<max_distance_m<=MAX_DISTANCE_M:
            return None
        try:
            with self._open() as conn:
                meta=dict(conn.execute("SELECT key,value FROM metadata"))
                if not _valid_metadata(meta):return None
                start=self._snap(conn,*a,max_snap_m);end=self._snap(conn,*b,max_snap_m)
                if start is None or end is None:return None
                gap=start[0]+end[0]
                result=self._search(conn,start,end,float(max_distance_m)-gap)
                if result is None:return None
                metres,path=result
                return {"type":"osm_pedestrian_path","path":path,"distance_m":round(metres),
                        "estimated_seconds":math.ceil((metres+gap)/WALK_MPS),
                        "origin_snap_m":round(start[0]),"destination_snap_m":round(end[0]),
                        "snap_confidence":"near_network" if max(start[0],end[0])<=15 else "unverified_gap",
                        "evidence":{"source":SOURCE,"snapshot":meta["snapshot"],"sha256":meta["sha256"],"snapshot_basis":meta.get("snapshot_basis","server_last_modified"),"retrieved_at":meta.get("retrieved_at"),"attribution":ATTRIBUTION,
                                    "license_url":LICENSE_URL,"walking_speed_mps":WALK_MPS},
                        "note":NOTE}
        except _WalkLimit as exc:
            self._request.limit = str(exc)
            return None
        except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError):
            self._request.limit = "walking_read_failed"
            return None
