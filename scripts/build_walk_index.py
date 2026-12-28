"""Build the optional local ODbL pedestrian graph from the exact OSM source."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.request import Request,build_opener,HTTPRedirectHandler
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from transitsense import USER_AGENT
from transitsense.walking import (SOURCE,SOURCE_SHA256,SCHEMA,GraphWriter,node_passable,
                                  _base_metadata,_finish_graph)

SOURCE_MAX=125*1024*1024

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("Unexpected redirect from canonical OSM source")

def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z")


def download(target):
    size=0
    opener=build_opener(NoRedirect())
    with opener.open(Request(SOURCE,headers={"User-Agent":USER_AGENT + " (local OSM graph builder)"}),timeout=60) as src,target.open("wb") as out:
        if src.geturl()!=SOURCE:
            raise ValueError("Unexpected OSM download source")
        modified=src.headers.get("Last-Modified")
        while True:
            chunk=src.read(1024*1024)
            if not chunk:break
            size+=len(chunk)
            if size>SOURCE_MAX:raise ValueError("OSM archive exceeds expected maximum")
            out.write(chunk)
    fetched=datetime.now(timezone.utc)
    try:
        snap=parsedate_to_datetime(modified)
        if snap.tzinfo is None or snap>fetched:raise ValueError
        return {"snapshot":utc(snap),"snapshot_basis":"server_last_modified","retrieved_at":utc(fetched)}
    except (ValueError,TypeError,AttributeError,OverflowError):
        return {"snapshot":utc(fetched),"snapshot_basis":"retrieval_time_not_source_age","retrieved_at":utc(fetched)}

def verify_source(pbf,allow_refresh=False):
    if not pbf.is_file() or pbf.stat().st_size>SOURCE_MAX:
        raise ValueError("Missing or oversized OSM source")
    digest=hashlib.sha256()
    with pbf.open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):
            digest.update(chunk)
    if digest.hexdigest()!=SOURCE_SHA256 and not allow_refresh:
        raise ValueError("OSM source hash differs from this release's documented snapshot. Supply the exact PBF or re-run with --refresh to retrieve and record the new canonical snapshot.")
    return digest.hexdigest()

def build(pbf,walk_dir,refresh=None):
    try:import osmium
    except ImportError as exc:raise ValueError("Install the optional graph builder with python -m pip install osmium before running this script.") from exc
    digest=verify_source(pbf,allow_refresh=refresh is not None)
    metadata=_base_metadata()
    if refresh is not None and digest!=SOURCE_SHA256:
        metadata.update(refresh,sha256=digest)
    walk_dir.mkdir(parents=True,exist_ok=True)
    target=walk_dir/"walk.sqlite3"
    fd,temp=tempfile.mkstemp(prefix="walk-",suffix=".tmp",dir=walk_dir)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp)) as conn,conn:
            conn.executescript("PRAGMA journal_mode=DELETE; PRAGMA synchronous=NORMAL;"+SCHEMA)
            writer=GraphWriter(conn)
            class Extract(osmium.SimpleHandler):
                def __init__(self):super().__init__();self.blocked=set()
                def node(self,n):
                    if n.tags and not node_passable(dict(n.tags)):
                        self.blocked.add(n.id)
                def way(self,w):
                    tags=dict(w.tags)
                    if "highway" not in tags:return
                    def coordinates():
                        for n in w.nodes:
                            if n.location.valid():yield n.ref,n.lat,n.lon
                            else:yield n.ref,None,None
                    writer.add_way(coordinates(),tags,self.blocked)
            src=Extract();src.apply_file(str(pbf),locations=True,idx="flex_mem")
            counts=_finish_graph(conn,writer,metadata)
        os.replace(temp,target)
    finally:
        if os.path.exists(temp):os.remove(temp)
    return {**counts,"path":str(target),"bytes":target.stat().st_size,"source_sha256":digest,"source":SOURCE,"source_snapshot":metadata["snapshot"],"snapshot_basis":metadata.get("snapshot_basis","server_last_modified")}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pbf",type=Path,help="Exact local source archive; omit to fetch documented snapshot")
    p.add_argument("--refresh",action="store_true",help="Fetch the newer canonical OSM snapshot, record its actual hash and timestamp basis")
    p.add_argument("--walk-dir",type=Path,default=Path(os.environ.get("TRANSITSENSE_WALK_DIR",".transitsense/walk")))
    args=p.parse_args()
    try:
        if args.pbf and args.refresh:p.error("--refresh must fetch the canonical source; do not combine it with --pbf")
        if args.pbf:result=build(args.pbf,args.walk_dir)
        else:
            with tempfile.TemporaryDirectory(prefix="transitsense-walk-") as folder:
                source=Path(folder)/"source.osm.pbf";observed=download(source);result=build(source,args.walk_dir,observed if args.refresh else None)
    except (ValueError,OSError,RuntimeError,sqlite3.Error) as exc:p.exit(1,"Walking graph not built: "+str(exc)+"\n")
    print(json.dumps(result,indent=2))

if __name__=="__main__":main()
