"""Load the paired community GTFS schedule metadata without extracting archives."""
from . import USER_AGENT
from urllib.request import Request,urlopen
from zipfile import ZipFile
from io import BytesIO,TextIOWrapper
from csv import DictReader

BUS_STATIC="https://raw.githubusercontent.com/reclaimchennai/India_GTFS/main/telangana/tgsrtc.zip"
METRO_STATIC="https://raw.githubusercontent.com/reclaimchennai/India_GTFS/main/telangana/hyderabad/metro.zip"
MAX_ZIP=40*1024*1024
MAX_MEMBER=80*1024*1024

def rows(z,name):
    info=z.getinfo(name)
    if info.file_size>MAX_MEMBER: raise ValueError("GTFS member too large")
    with z.open(info) as f, TextIOWrapper(f,encoding="utf-8-sig",newline="") as txt:
        return list(DictReader(txt))

def parse_catalog(raw,source):
    with ZipFile(BytesIO(raw)) as z:
        info=rows(z,"feed_info.txt")
        route_rows=rows(z,"routes.txt")
        stop_rows=rows(z,"stops.txt")
    version=info[0].get("feed_version") if info else None
    return {"source":source,"feed_version":version,
            "feed_start_date":info[0].get("feed_start_date") if info else None,
            "feed_end_date":info[0].get("feed_end_date") if info else None,
            "routes":{r["route_id"]:{"number":r.get("route_short_name"),"name":r.get("route_long_name")} for r in route_rows},
            "stop_records":len(stop_rows)}

def fetch_catalog(source):
    with urlopen(Request(source,headers={"User-Agent":USER_AGENT}),timeout=40) as r:
        raw=r.read(MAX_ZIP+1)
    if len(raw)>MAX_ZIP: raise ValueError("GTFS archive too large")
    return parse_catalog(raw,source)
