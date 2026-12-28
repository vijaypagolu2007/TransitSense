"""Read-only, in-memory Hyderabad bus and metro feed adapters."""
from urllib.error import HTTPError
from . import USER_AGENT
from urllib.request import Request, HTTPRedirectHandler, build_opener
from collections import Counter
from dataclasses import dataclass
import json
import math
import time

BUS_BASE = "https://maps.reclaim.city/tgsrtc/rt/"
METRO_BASE = "https://metro.reclaim.city/rt/hyderabad/"
CREDIT = "TGSRTC live bus data via reclaim.city (community-maintained, unofficial)."
# Rough demonstration bounding box, not GHMC's official boundary.
BBOX = (17.2, 17.7, 78.2, 78.7)
BUS_MAX_AGE = 90
METRO_MAX_AGE = 600
MAX_RESPONSE = 30 * 1024 * 1024
# Fixed read-only feeds only. Never follow redirects (including HTTPS to HTTP
# or another local/remote host), even if an upstream service is compromised.
LIVE_URLS = frozenset({
    BUS_BASE + "status.json", BUS_BASE + "vehicle_positions.json",
    BUS_BASE + "trip_updates.json", METRO_BASE + "status.json",
    METRO_BASE + "service_alerts.json",
})


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def now_epoch():
    return int(time.time())


def _unique_fields(pairs):
    # Default JSON decoding silently chooses the last timestamp, identity
    # or cancellation flag. Never resolve conflicting feed data by order.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate live feed field")
    return fields


def _invalid_constant(_value):
    raise ValueError("Non-finite live feed number")


def get_json(url):
    if not isinstance(url, str) or url not in LIVE_URLS:
        raise ValueError("Unsupported live feed URL")
    request = Request(url, headers={"User-Agent":USER_AGENT + " (read-only prototype)", "Accept":"application/json"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=25) as response:
            raw = response.read(MAX_RESPONSE+1)
    except HTTPError as err:
        try:
            err.close()
        except Exception:
            pass
        raise ValueError("Live feed request failed or redirected") from None
    if len(raw)>MAX_RESPONSE:
        raise ValueError("Response exceeds size limit")
    result = json.loads(raw, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    if not isinstance(result, dict):
        raise ValueError("Expected JSON object")
    return result


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n=float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError, OverflowError):
        return None


def integer(value):
    n=number(value)
    return int(n) if n is not None and n.is_integer() else None


def fresh(stamp, now, max_age=BUS_MAX_AGE):
    t=integer(stamp)
    return t is not None and t>0 and -30<=now-t<=max_age


def header(data):
    h=data.get("header")
    if not isinstance(h,dict) or h.get("incrementality","FULL_DATASET")!="FULL_DATASET":
        raise ValueError("Missing or non-full GTFS realtime header")
    stamp=integer(h.get("timestamp"))
    if stamp is None or stamp<=0:
        raise ValueError("Missing/invalid feed timestamp")
    return stamp, h.get("feedVersion")


def entities(data):
    value=data.get("entity",[])
    if not isinstance(value,list):
        raise ValueError("Invalid entity list")
    return value


def inside(position):
    lat=number(position.get("latitude"))
    lon=number(position.get("longitude"))
    return lat is not None and lon is not None and BBOX[0]<=lat<=BBOX[1] and BBOX[2]<=lon<=BBOX[3]


@dataclass(frozen=True)
class CityBus:
    route_id: str | None
    trip_id: str | None
    direction_id: int | None


@dataclass(frozen=True)
class CitySnapshot:
    timestamp: int
    static_version: str | None
    fresh: bool
    statewide_entities: int
    within_bbox: int
    stale_in_bbox: int
    malformed: int
    buses: tuple[CityBus,...]


def parse_positions(data, now):
    stamp, version=header(data)
    rows=entities(data)
    buses=[]
    area=old=invalid=0
    unique=set()
    for e in rows:
        if not isinstance(e,dict) or not isinstance(e.get("vehicle"),dict):
            invalid+=1
            continue
        v=e["vehicle"]
        p=v.get("position")
        if not isinstance(p,dict) or number(p.get("latitude")) is None or number(p.get("longitude")) is None:
            invalid+=1
            continue
        if not inside(p): continue
        area+=1
        if not fresh(v.get("timestamp"),now):
            old+=1
            continue
        vid=v.get("vehicle",{}).get("id") if isinstance(v.get("vehicle"),dict) else None
        # ID is used only for in-memory deduplication; never output or persist it.
        key=vid or e.get("id")
        if not isinstance(key,str) or not key:
            invalid+=1
            continue
        if key in unique: continue  # duplicate position or entity
        unique.add(key)
        trip=v.get("trip") if isinstance(v.get("trip"),dict) else {}
        route=trip.get("routeId")
        tid=trip.get("tripId")
        buses.append(CityBus(route if isinstance(route,str) and route else None,
                             tid if isinstance(tid,str) and tid else None,
                             integer(trip.get("directionId"))))
    return CitySnapshot(stamp,version,fresh(stamp,now),len(rows),area,old,invalid,tuple(buses))


def bus_health(s):
    return {"status":"fresh" if s.fresh else "unknown_stale",
            "feed_timestamp":s.timestamp, "static_feed_version":s.static_version,
            "statewide_entity_count":s.statewide_entities,"hyderabad_bbox_entities":s.within_bbox,
            "fresh_unique_in_bbox":len(s.buses) if s.fresh else None,
            "stale_positions_in_bbox":s.stale_in_bbox,"malformed_entities":s.malformed,
            "matched_trip_count":sum(b.trip_id is not None and b.route_id is not None for b in s.buses) if s.fresh else None,
            "bounding_box":BBOX,"source":BUS_BASE+"vehicle_positions.json","attribution":CREDIT,
            "coverage_note":"Approximate Hyderabad area only; this is not a city boundary or service-availability guarantee."}


def live_routes(s):
    if not s.fresh:
        return []
    counts=Counter(b.route_id for b in s.buses if b.route_id and b.trip_id)
    return [{"route_id":r,"fresh_matched_buses":n} for r,n in sorted(counts.items(),key=lambda x:(-x[1],x[0]))]


def fetch_positions():
    return parse_positions(get_json(BUS_BASE+"vehicle_positions.json"),now_epoch())


def _event_time(event):
    if not isinstance(event,dict):
        return None
    return integer(event.get("time"))


def route_report(s, updates, route_id, stop_id, now):
    """Return only derived aggregates/stop estimates; no raw positions/vehicle identifiers."""
    health=bus_health(s)
    base={"route_id":route_id,"stop_id":stop_id,"source":BUS_BASE+"vehicle_positions.json",
          "trip_updates_source":BUS_BASE+"trip_updates.json","feed_timestamp":s.timestamp,"attribution":CREDIT,
          "status":"unknown","matched_buses":None,"future_arrivals":[]}
    if not s.fresh or not fresh(s.timestamp,now):
        return base|{"reason":"Vehicle feed is stale or future-dated."}
    matches=[b for b in s.buses if b.route_id==route_id and b.trip_id]
    base["matched_buses"]=len(matches)
    if not matches:
        return base|{"reason":"No fresh matched bus observed for this exact route ID within the approximate Hyderabad area. Service availability is unknown."}
    base["status"]="route_observed"
    base["reason"]="Fresh bus positions are associated with this exact route ID; this does not verify the whole itinerary."
    if not stop_id:
        return base
    try:
        stamp,version=header(updates)
        if not fresh(stamp,now) or not s.static_version or version!=s.static_version or abs(stamp-s.timestamp)>BUS_MAX_AGE:
            return base|{"arrival_status":"unknown","arrival_reason":"Trip updates are stale, unsynchronized or use a different static feed version."}
        tids={b.trip_id for b in matches}
        estimates=set()
        updated=0
        for entity in entities(updates):
            if not isinstance(entity,dict): continue
            tu=entity.get("tripUpdate")
            if not isinstance(tu,dict) or not isinstance(tu.get("trip"),dict): continue
            trip=tu["trip"]
            if trip.get("tripId") not in tids or trip.get("routeId",route_id)!=route_id or not fresh(tu.get("timestamp"),now):
                continue
            if trip.get("scheduleRelationship") in ("CANCELED","DELETED"):
                continue
            times=tu.get("stopTimeUpdate",[])
            if not isinstance(times,list): continue
            for stop in times:
                if not isinstance(stop,dict) or stop.get("stopId")!=stop_id or stop.get("scheduleRelationship") in ("SKIPPED","NO_DATA"):
                    continue
                arrival=_event_time(stop.get("arrival"))
                if arrival is not None and now<=arrival<=now+4*3600:
                    estimates.add(arrival)
                    updated+=1
        base["future_arrivals"]=sorted(estimates)[:5]
        base["arrival_status"]="estimated" if estimates else "unknown"
        base["arrival_reason"]="Community-feed predicted arrivals, not guaranteed or independently validated." if estimates else "No fresh future arrival estimate matched the saved stop and route."
        base["trip_feed_timestamp"]=stamp
        return base
    except (ValueError, TypeError):
        return base|{"arrival_status":"unknown","arrival_reason":"Malformed trip update data."}


def fetch_route(route_id, stop_id=None):
    s=fetch_positions()
    if stop_id:
        try:
            data=get_json(BUS_BASE+"trip_updates.json")
        except (OSError,ValueError):
            data={}
    else:
        data={}
    return route_report(s,data,route_id,stop_id,now_epoch())


def metro_health(status,alerts,now):
    """A newly generated file is not proof that upstream service notices are fresh."""
    stamp,_=header(alerts)
    sources=status.get("sources")
    valid=isinstance(sources,list) and bool(sources) and all(
        isinstance(q,dict) and q.get("ok") is True and fresh(q.get("fetched_at"),now,METRO_MAX_AGE) for q in sources
    )
    fresh_feed=(status.get("network")=="hyderabad" and status.get("ok") is True and
                integer(status.get("feed_time"))==stamp and fresh(stamp,now,METRO_MAX_AGE) and valid)
    stamps=[integer(s.get("fetched_at")) for s in sources if isinstance(s,dict)] if isinstance(sources,list) else []
    stamps=[t for t in stamps if t is not None]
    return {"status":"fresh" if fresh_feed else "unknown_upstream_freshness","feed_timestamp":stamp,
            "upstream_source_timestamps":stamps,"alert_count":len(entities(alerts)) if fresh_feed else None,
            "reason":"Current notices can be checked." if fresh_feed else "Upstream notices are stale/unverified, even if the JSON file was just generated.",
            "source":METRO_BASE+"service_alerts.json","status_source":METRO_BASE+"status.json",
            "attribution":"Hyderabad Metro operator notices via reclaim.city (community feed). No train positions."}
