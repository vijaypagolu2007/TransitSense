"""Bounded aggregate-only audit of public community TGSRTC realtime identities.

Three snapshots, 46s apart after each completion. No joins by location, vehicle
ID across snapshots, names, or timetable inference. A static route association
is not a confirmed trip, arrival, or service. No raw payload is written.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import sqlite3
import time
from transitsense import map_snapshot as ms, evidence as ev
from transitsense.live import get_json, header, fresh, inside, integer, number, BUS_MAX_AGE

URLS=(ms.BUS_STATUS,ev.POSITIONS,ev.UPDATES)
LABELS=('status','positions','trip_updates')
IST=timezone(timedelta(hours=5,minutes=30))

def desc(value):
    if not isinstance(value,dict): return (None,None,None,None,None,None)
    return tuple(value.get(k) if not isinstance(value.get(k),(list,dict)) else False for k in ('routeId','tripId','startDate','startTime','directionId','scheduleRelationship'))

def canonical(rows, now):
    """Same physical scope as map_snapshot, with stricter identity conflict detection."""
    c=Counter(); records=[];aliases=defaultdict(set)
    for ent in rows:
        c['raw_entities']+=1
        if not isinstance(ent,dict) or ent.get('isDeleted') is True or not isinstance(ent.get('vehicle'),dict):
            c['invalid_or_deleted']+=1; continue
        v=ent['vehicle'];p=v.get('position'); t=integer(v.get('timestamp'))
        if not isinstance(p,dict) or not inside(p): c['outside_or_invalid_position']+=1;continue
        c['in_bounds']+=1
        if not fresh(t,now): c['not_fresh_in_bounds']+=1;continue
        c['fresh_in_bounds_before_dedup']+=1
        embedded=v.get('vehicle'); key=ms._identifier(embedded.get('id')) if isinstance(embedded,dict) else None
        eid=ms._identifier(ent.get('id'))
        if not key and not eid: c['missing_dedup_identity']+=1;continue
        if key and eid: aliases[eid].add(key)
        d=desc(v.get('trip')); records.append((key,eid,(number(p['latitude']),number(p['longitude']),t,d)))
    accepted={}; conflicts=set()
    for eid,keys in aliases.items():
        if len(keys)>1:conflicts.update(keys);conflicts.add(eid)
    for key,eid,record in records:
        keys=aliases.get(eid,set());key=key or (next(iter(keys)) if len(keys)==1 else eid)
        if key in accepted and accepted[key]!=record:conflicts.add(key)
        accepted[key]=record
    c['conflicting_identity_keys']=sum(key in conflicts for key in accepted)
    c['qualifying']=sum(key not in conflicts for key in accepted)
    return c,[r[3] for k,r in accepted.items() if k not in conflicts]

def classify(d,routes,trips):
    route,trip,day,start,direction,rel=d
    if not ev._relationship(rel):return 'invalid_relationship',None
    rid=ms._identifier(route);tid=ms._identifier(trip)
    if (route is not None and not rid) or (trip is not None and not tid):return 'malformed_descriptor',None
    if not rid and not tid:return 'missing_both',None
    mapped=trips.get(tid) if tid else None
    if mapped and rid and mapped!=rid:return 'descriptor_conflict',None
    if rid in routes:return ('exact_route_with_exact_trip' if mapped else 'exact_route_only' if not tid else 'exact_route_trip_outside_index'),rid
    if mapped in routes and not rid:return 'exact_trip_to_route_missing_route',mapped
    if rid or tid:return 'outside_local_index',None
    return 'missing_both',None

def update_keys(data,now,conn,trips,routes):
    """Require per-update freshness, exact trip/route/date, active calendar and
    consistent optional direction/start time. Return ephemeral exact keys only.
    """
    counts=Counter(); keys=set(); bad=set();seen={}
    for ent in data.get('entity',[]):
        counts['entities']+=1
        if not isinstance(ent,dict) or ent.get('isDeleted') is True:continue
        u=ent.get('tripUpdate')
        if not isinstance(u,dict):continue
        d=desc(u.get('trip'));rid,tid,day,start,direction,rel=d
        if not isinstance(tid,str) or not isinstance(rid,str) or trips.get(tid)!=rid or rid not in routes:continue
        if not isinstance(day,str):continue
        try: service_day=datetime.strptime(day,'%Y%m%d').date()
        except ValueError:continue
        if day!=service_day.strftime('%Y%m%d'):continue
        row=conn.execute('SELECT service_id,direction_id FROM trips WHERE trip_id=?',(tid,)).fetchone()
        if not row or not ev._active(conn,row[0],service_day):continue
        if direction is not None and integer(direction)!=row[1]:continue
        if start is not None:
            first=conn.execute('SELECT departure FROM stop_times WHERE trip_id=? ORDER BY sequence LIMIT 1',(tid,)).fetchone()
            if not first or ev._clock_secs(start)!=first[0]:continue
        if not fresh(u.get('timestamp'),now):continue
        key=(tid,rid,day); counts['fresh_exact_dated_indexed_rows']+=1
        if not ev._relationship(rel): bad.add(key);continue
        fingerprint=(start,direction,tuple(sorted((x.get('stopId'),x.get('stopSequence')) for x in u.get('stopTimeUpdate',[]) if isinstance(x,dict) and isinstance(x.get('stopId'),str) and isinstance(x.get('stopSequence'),int))))
        if key in seen and seen[key]!=fingerprint:bad.add(key)
        seen[key]=fingerprint;keys.add(key)
    counts['unambiguous_exact_dated_trip_keys']=len(keys-bad)
    counts['conflicting_or_nonscheduled_keys']=len(bad)
    return counts,keys-bad

def clock_stamp(ts):return datetime.fromtimestamp(ts,IST).isoformat()
def source_gate(data,now,expected,status_stamp):
    if not isinstance(data,dict):return 'unavailable',None,None
    try:stamp,version=header(data); rows=data.get('entity')
    except (ValueError,TypeError):return 'malformed',None,None
    if not isinstance(rows,list) or len(rows)>ms.MAX_ENTITIES:return 'malformed',stamp,None
    if not fresh(stamp,now) or not fresh(status_stamp,now) or abs(stamp-status_stamp)>ms.MAX_STATUS_SKEW:return 'stale_or_out_of_sync',stamp,None
    if ms._version(version)!=expected:return 'version_missing_or_mismatch',stamp,None
    return 'accepted',stamp,rows

def sample(conn,n,fetch=get_json,clock=lambda:int(time.time())):
    data={}; requests={}; started=clock()
    for url,label in zip(URLS,LABELS):
        try:data[label]=fetch(url);requests[label]='received'
        except Exception:requests[label]='failed'
    now=clock();status=data.get('status');status_stamp=integer(status.get('feed_time')) if isinstance(status,dict) else None
    report={'sample':n,'started_ist':clock_stamp(started),'completed_ist':clock_stamp(now),'requests':requests,'status_age_s':now-status_stamp if status_stamp else None}
    meta=dict(conn.execute('SELECT key,value FROM metadata'));version=ms._version(meta.get('feed_version'))
    if not version or meta.get('mode')!='bus':raise ValueError('Expected a versioned bus index')
    report['index_version']=version
    if not isinstance(status,dict) or status.get('ok') is not True or not fresh(status_stamp,now):
        return report|{'status':'status_rejected','position_gate':'not_evaluated','update_gate':'not_evaluated'}
    pg,pt,rows=source_gate(data.get('positions'),now,version,status_stamp);ug,ut,updates=source_gate(data.get('trip_updates'),now,version,status_stamp)
    report.update(status='accepted' if pg=='accepted' else 'positions_rejected',position_gate=pg,update_gate=ug,position_age_s=now-pt if pt else None,update_age_s=now-ut if ut else None)
    if pg!='accepted':return report
    routes={r[0] for r in conn.execute('SELECT route_id FROM routes')};trips=dict(conn.execute('SELECT trip_id,route_id FROM trips'))
    counts,descriptors=canonical(rows,now); cats=Counter();corroborated=Counter()
    existing=ms._point_observations(rows,now)
    if ug=='accepted': uc,uk=update_keys(data['trip_updates'],now,conn,trips,routes);report['updates']=dict(uc)
    else:uk=set()
    for d in descriptors:
        cat,rid=classify(d,routes,trips);cats[cat]+=1
        route,trip,day,*_=d
        # Exact trip/date only; never use vehicle identity to bridge feeds.
        if rid and isinstance(trip,str) and isinstance(day,str) and (trip,rid,day) in uk:corroborated[cat]+=1
    report.update(physical_counts=dict(counts),identity_categories=dict(cats),corroborated_exact_dated_trip=dict(corroborated),existing_map_qualifying=len(existing),existing_map_exact_route=sum(p[3] in routes for p in existing))
    assert sum(cats.values())==counts['qualifying']
    return report

def summarize(samples):
    c=Counter();m=Counter();co=Counter();valid=[s for s in samples if s['status']=='accepted']
    for s in valid:c.update(s['identity_categories']);m.update(s['physical_counts']);co.update(s['corroborated_exact_dated_trip'])
    return {'valid_position_snapshots':len(valid),'valid_update_snapshots':sum(s['update_gate']=='accepted' for s in valid),'samples':len(samples),'identity_categories':dict(c),'physical_counts':dict(m),'corroborated_exact_dated_trip':dict(co),'existing_map_exact_route_sum':sum(s['existing_map_exact_route'] for s in valid),'scope_note':'Repeated observation instances, not unique fleet or service coverage. No identity tracking; static identity association not proof of service or arrival.'}

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--index',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();out=[]
    con=sqlite3.connect(a.index.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        for n in range(1,4):
            if n>1:time.sleep(46)
            row=sample(con,n);out.append(row);print(json.dumps(row,sort_keys=True),flush=True)
    finally:con.close()
    report={'method':'3 fixed snapshots, one bounded request each status/positions/trip_updates; 46s pause after completion; no retry; in-memory only','samples':out,'summary':summarize(out)}
    a.output.write_text(json.dumps(report,indent=2,sort_keys=True)+'\n',encoding='utf-8');print('SUMMARY',json.dumps(report['summary'],sort_keys=True),flush=True)
if __name__=='__main__':main()
