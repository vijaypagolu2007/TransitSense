from argparse import ArgumentParser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from contextlib import closing
import json
import os
import sqlite3
import sys
from zipfile import BadZipFile
from . import __version__
from .live import fetch_positions,bus_health,live_routes,get_json,metro_health,METRO_BASE,now_epoch,fetch_route
from .catalog import fetch_catalog,BUS_STATIC,METRO_STATIC
from .memory import connect,save,load,listings,record,history

IST = timezone(timedelta(hours=5,minutes=30))

def _departure(value):
    depart=datetime.fromisoformat(value)
    return depart.replace(tzinfo=IST) if depart.tzinfo is None else depart.astimezone(IST)

def _add_names(conn,out):
    # Resolve names only from exact indexed keys.
    for itinerary in out.get("journeys",[]):
        for leg in itinerary.get("legs",[]):
            r=conn.execute("SELECT short_name,long_name FROM routes WHERE route_id=?",(leg["route_id"],)).fetchone()
            if r:
                leg["route_number"],leg["route_name"]=r[0],r[1]
            for side in ("from","to"):
                r=conn.execute("SELECT name FROM stops WHERE stop_id=?",(leg[side+"_stop_id"],)).fetchone()
                if r:
                    leg[side+"_stop_name"]=r[0]
    return out

def main(argv=None):
    p=ArgumentParser(description="TransitSense Hyderabad live data prototype")
    p.add_argument("--version", action="version", version=f"TransitSense Hyderabad {__version__}")
    p.add_argument("--db",default=".transitsense/memory.sqlite3")
    p.add_argument("--index-dir",default=os.environ.get("TRANSITSENSE_INDEX_DIR", ".transitsense/index"),help="Separate local static GTFS indexes (or TRANSITSENSE_INDEX_DIR)")
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("feed",help="Freshness and aggregates for Hyderabad-area buses")
    r=sub.add_parser("routes",help="Observed matched route IDs; optional paired GTFS names")
    r.add_argument("--names",action="store_true",help="Download the paired statewide schedule (~25 MB)")
    r.add_argument("--limit",type=int,default=15)
    sub.add_parser("metro",help="Verify service-notice upstream freshness")
    sub.add_parser("metro-catalog",help="Read the separate community metro schedule metadata")
    s=sub.add_parser("save"); s.add_argument("name"); s.add_argument("--route",required=True); s.add_argument("--stop")
    c=sub.add_parser("check"); c.add_argument("name")
    sub.add_parser("list")
    h=sub.add_parser("history"); h.add_argument("name")
    idx=sub.add_parser("index",help="Build a local versioned GTFS routing index")
    idx.add_argument("mode",choices=("bus","metro"))
    idx.add_argument("--zip",type=Path,help="Optional paired local GTFS ZIP instead of download")
    stops=sub.add_parser("stops",help="Find exact stop and station/platform IDs")
    stops.add_argument("mode",choices=("bus","metro"))
    stops.add_argument("query")
    stops.add_argument("--limit",type=int,default=10)
    journey=sub.add_parser("journey",help="Find scheduled or explicitly estimated station-to-station journeys")
    journey.add_argument("mode",choices=("bus","metro"))
    journey.add_argument("--from",dest="origin_id",required=True)
    journey.add_argument("--to",dest="destination_id",required=True)
    journey.add_argument("--depart",required=True,help="YYYY-MM-DDTHH:MM in India time, or ISO offset")
    journey.add_argument("--max-transfers",type=int,choices=(0,1),default=1)
    journey.add_argument("--limit",type=int,default=5)
    sc=sub.add_parser("save-commute",help="Explicitly save a named journey preference locally")
    sc.add_argument("name"); sc.add_argument("--mode",choices=("bus","metro"),required=True)
    sc.add_argument("--from",dest="origin_id",required=True); sc.add_argument("--to",dest="destination_id",required=True)
    sc.add_argument("--depart-time",help="Preferred local HH:MM"); sc.add_argument("--arrive-by",help="Preferred local HH:MM")
    sc.add_argument("--max-transfers",type=int,choices=(0,1),default=1)
    sub.add_parser("commutes",help="List locally saved commute preferences")
    fc=sub.add_parser("forget-commute",help="Explicitly remove a saved commute and its derived summary")
    fc.add_argument("name")
    cc=sub.add_parser("check-commute",help="Deterministically check a saved commute without an LLM")
    cc.add_argument("name"); cc.add_argument("--depart",help="ISO local date/time; otherwise today at the saved departure time")
    cc.add_argument("--limit",type=int,choices=range(1,6),default=1)
    cc.add_argument("--no-live",action="store_true",help="Schedule only; no live feed requests")
    cc.add_argument("--remember-observation",action="store_true",help="Explicitly remember the derived route count for a fresh direct bus check")
    ask=sub.add_parser("ask",help="Ask the optional Gemini tool-calling agent; requires GEMINI_API_KEY and model selection")
    ask.add_argument("question"); ask.add_argument("--model",help="Override GEMINI_MODEL")
    ask.add_argument("--max-steps",type=int,choices=range(1,7),default=6)
    server=sub.add_parser("serve",help="Start the private, local browser console (loopback only)")
    server.add_argument("--port",type=int,default=8765)
    args=p.parse_args(argv)
    try:
        if args.command=="serve":
            from .webserver import serve
            if not 1<=args.port<=65535:
                raise ValueError("Port must be between 1 and 65535")
            serve(args.index_dir,args.db,port=args.port)
            return 0
        if args.command in ("index","stops","journey"):
            from .gtfs import build_index,open_index,search_stops
            db_path=Path(args.index_dir)/(args.mode+".sqlite3")
            if args.command=="index":
                out=build_index(args.mode,db_path,args.zip)
            elif args.command=="stops":
                if not 1<=args.limit<=100:
                    raise ValueError("Limit must be between 1 and 100")
                with closing(open_index(db_path)) as conn:
                    out={"mode":args.mode,"query":args.query,"candidates":search_stops(conn,args.query,args.limit),
                         "note":"Use exact stop IDs; station and direction/platform candidates are intentionally kept distinct."}
            else:
                from .routing import plan_journeys
                if not 1<=args.limit<=20:
                    raise ValueError("Limit must be between 1 and 20")
                depart=_departure(args.depart)
                with closing(open_index(db_path)) as conn:
                    out=_add_names(conn,plan_journeys(conn,args.origin_id,args.destination_id,depart,args.max_transfers,args.limit))
        elif args.command in ("save-commute","commutes","forget-commute","check-commute"):
            from .commutes import save_commute,get_commute,list_commutes,forget_commute,get_commute_observation,record_commute_observation
            if args.command=="commutes":
                out=list_commutes(args.db)
            elif args.command=="forget-commute":
                out={"forgotten":forget_commute(args.db,args.name),"name":args.name}
            elif args.command=="save-commute":
                from .gtfs import open_index
                with closing(open_index(Path(args.index_dir)/(args.mode+".sqlite3"))) as conn:
                    for stop in (args.origin_id,args.destination_id):
                        if not conn.execute("SELECT 1 FROM stops WHERE stop_id=?",(stop,)).fetchone():
                            raise ValueError("Unknown exact stop ID; use stops to find the correct ID")
                out=save_commute(args.db,args.name,args.mode,args.origin_id,args.destination_id,args.depart_time,args.arrive_by,args.max_transfers)
            else:
                from .gtfs import open_index
                from .routing import plan_journeys
                from .evidence import LiveEvidence
                saved=get_commute(args.db,args.name)
                if saved is None:
                    raise ValueError("Unknown saved commute")
                if args.depart:
                    depart=_departure(args.depart)
                elif saved.get("depart_time"):
                    depart=_departure(datetime.now(IST).date().isoformat()+"T"+saved["depart_time"])
                else:
                    raise ValueError("Provide --depart or save a preferred departure time")
                if saved.get("arrive_by"):
                    deadline=_departure(depart.date().isoformat()+"T"+saved["arrive_by"])
                    if saved.get("depart_time") and saved["arrive_by"]<saved["depart_time"]:
                        # Only a saved overnight window rolls to the next day.
                        deadline+=timedelta(days=1)
                else:
                    deadline=None
                mode=saved["mode"]
                with closing(open_index(Path(args.index_dir)/(mode+".sqlite3"))) as conn:
                    out=_add_names(conn,plan_journeys(conn,saved["origin_id"],saved["destination_id"],depart,saved["max_transfers"],args.limit))
                    out["saved_commute"]=saved
                    out["arrive_by"]=deadline.isoformat() if deadline else None
                    live=None if args.no_live else LiveEvidence()
                    for itinerary in out.get("journeys",[]):
                        last=itinerary["legs"][-1]
                        if deadline:
                            end=last.get("arrival") or (last.get("arrival_window") or [None])[-1]
                            itinerary["scheduled_deadline_status"]=("schedule_suggests_within_deadline" if end and _departure(end)<=deadline else "schedule_does_not_show_arrival_by_deadline" if end else "unknown")
                        if live:
                            itinerary["live_evidence"]=live.check(mode,itinerary,conn)
                        else:
                            itinerary["live_evidence"]={"status":"not_evaluated"}
                    out["live_status"]="see_per_journey_evidence" if live and out.get("journeys") else "not_evaluated"
                    out["note"]="This is a deterministic schedule check and live evidence overlay, not a guaranteed arrival or an AI-generated answer."
                    prior=get_commute_observation(args.db,args.name)
                    if prior is not None:
                        out["previous_observation"]={"historical_only":True,**prior}
                    if args.remember_observation:
                        out["observation_change"]={"changed":False,"note":"No qualifying fresh direct bus observation to remember."}
                        journeys=out.get("journeys",[])
                        if mode=="bus" and live and len(journeys)==1 and len(journeys[0]["legs"])==1:
                            annotation=journeys[0]["live_evidence"]
                            legs=annotation.get("legs",[])
                            source=annotation.get("source_details",{}).get("vehicle_positions",{})
                            if (len(legs)==1 and legs[0].get("status") in {"route_observed","provider_matched_trip","board_prediction_available","leg_prediction_available"}
                                and source.get("status")=="fresh" and source.get("version_matches") is True
                                and annotation.get("static_feed_version")):
                                out["observation_change"]=record_commute_observation(args.db,args.name,{
                                    "status":"route_observed","matched_buses":legs[0].get("matched_buses"),
                                    "feed_timestamp":source.get("timestamp"),"static_route_id":journeys[0]["legs"][0]["route_id"],
                                    "static_feed_version":annotation["static_feed_version"]},annotation["checked_at"])

        elif args.command=="ask":
            from .agent import run_agent
            from .gemini import GeminiModel
            out=run_agent(args.question,model=GeminiModel(model=args.model),index_dir=args.index_dir,memory_db=args.db,max_steps=args.max_steps)
        elif args.command=="feed":
            out=bus_health(fetch_positions())
        elif args.command=="routes":
            if not 1<=args.limit<=100: raise ValueError("Limit must be between 1 and 100")
            s=fetch_positions(); items=live_routes(s)[:args.limit]
            out={"health":bus_health(s),"routes":items}
            if args.names and items:
                cat=fetch_catalog(BUS_STATIC)
                out["catalog_source"]=cat["source"]
                out["catalog_version"]=cat["feed_version"]
                out["catalog_version_matches"]=cat["feed_version"]==s.static_version
                if out["catalog_version_matches"]:
                    for row in items:
                        row["schedule_metadata"]=cat["routes"].get(row["route_id"])
        elif args.command=="metro":
            out=metro_health(get_json(METRO_BASE+"status.json"),get_json(METRO_BASE+"service_alerts.json"),now_epoch())
        elif args.command=="metro-catalog":
            out=fetch_catalog(METRO_STATIC)
        else:
            with closing(connect(args.db)) as db:
                if args.command=="save":
                    save(db,args.name,args.route,args.stop); out=load(db,args.name)
                elif args.command=="list": out=listings(db)
                elif args.command=="history": out=history(db,args.name)
                else:
                    j=load(db,args.name)
                    try: out=fetch_route(j["route_id"],j["stop_id"])
                    except (OSError,ValueError) as e: out={"status":"unknown","reason":"Live source unavailable: "+str(e)}
                    out["change"]=record(db,args.name,out)
        # Keep redirected JSON ASCII-safe independent of Windows console/pipe encoding.
        # JSON parsers recover every original Unicode character losslessly.
        print(json.dumps(out,indent=2,ensure_ascii=True))
        return 1 if args.command=="ask" and out.get("status") in {"invalid_action","unavailable","budget_exhausted"} else 0
    except (OSError,ValueError,KeyError,BadZipFile,sqlite3.Error) as e:
        print(("Error: "+str(e)).encode("ascii","backslashreplace").decode("ascii"),file=sys.stderr)
        return 1

if __name__=="__main__": raise SystemExit(main())
