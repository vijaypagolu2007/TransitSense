"""Only user preferences and derived observation summaries are persisted."""
import sqlite3
import json
from pathlib import Path

def connect(path):
    if path!=":memory:": Path(path).parent.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(path)
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE IF NOT EXISTS journeys(name TEXT PRIMARY KEY, route_id TEXT NOT NULL, stop_id TEXT);
      CREATE TABLE IF NOT EXISTS obs(name TEXT PRIMARY KEY, ts INTEGER NOT NULL, summary TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY, name TEXT NOT NULL, ts INTEGER NOT NULL, summary TEXT NOT NULL);
    """)
    return db

def save(db,name,route,stop=None):
    if not name.strip() or not route.strip(): raise ValueError("Name and exact route ID are required")
    old=db.execute("SELECT route_id,stop_id FROM journeys WHERE name=?",(name,)).fetchone()
    with db:
        if old and tuple(old)!=(route,stop): db.execute("DELETE FROM obs WHERE name=?",(name,))
        db.execute("INSERT INTO journeys VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET route_id=excluded.route_id,stop_id=excluded.stop_id",(name,route,stop))

def load(db,name):
    row=db.execute("SELECT * FROM journeys WHERE name=?",(name,)).fetchone()
    if row is None: raise ValueError("Unknown saved journey: "+name)
    return dict(row)

def listings(db):
    return [dict(row) for row in db.execute("SELECT * FROM journeys ORDER BY name")]

def record(db,name,report):
    if report["status"]!="route_observed":
        return {"changed":False,"note":"Unknown status; previous trustworthy observation retained."}
    # No raw coordinates, trip IDs, vehicle IDs, source text or estimated arrival times in storage.
    summary={"route_id":report["route_id"],"stop_id":report["stop_id"],"status":report["status"],
             "matched_buses":report["matched_buses"],"arrival_status":report.get("arrival_status")}
    value=json.dumps(summary,sort_keys=True)
    ts=report["feed_timestamp"]
    old=db.execute("SELECT * FROM obs WHERE name=?",(name,)).fetchone()
    if old and ts<old["ts"]: return {"changed":False,"note":"Older observation ignored."}
    if old and ts==old["ts"] and value!=old["summary"]: return {"changed":False,"note":"Conflicting same-timestamp observation ignored."}
    changed=old is None or old["summary"]!=value
    with db:
        if changed: db.execute("INSERT INTO history(name,ts,summary) VALUES(?,?,?)",(name,ts,value))
        db.execute("INSERT INTO obs VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET ts=excluded.ts,summary=excluded.summary",(name,ts,value))
    return {"changed":changed,"note":"Derived summary changed." if changed else "No summary change."}

def history(db,name):
    return [dict(r)|{"summary":json.loads(r["summary"])} for r in db.execute("SELECT * FROM history WHERE name=? ORDER BY id",(name,))]
