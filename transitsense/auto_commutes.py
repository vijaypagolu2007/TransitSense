"""Explicit revision-scoped local memory for automatic exact-stop commutes.

This module never evaluates routes or contacts a provider. Historical derived
records may describe earlier checks, not influence a current recommendation.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime,timedelta
from hashlib import sha256
import json
from pathlib import Path
import re,sqlite3,unicodedata
from uuid import uuid4
from .routing import IST

MAX_HISTORY=20
MAX_PROFILES=50
_REV=re.compile(r'[0-9a-f]{32}')
_DIGEST=re.compile(r'[0-9a-fA-F]{64}')
_VERSION=re.compile(r'[A-Za-z0-9_.:-]{1,128}')
_TIME=re.compile(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]')
_DATED_ISO=re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9](?:\.[0-9]{1,6})?)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])')
_TOKEN=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}')
_STATES=frozenset({'no_supported_journey','partial_search_no_option','schedule_only','deadline_estimated_missed','live_evidence_unknown','route_observed','provider_trip_evidence','alternative_recommended','confirmed_disruption_no_feasible_alternative'})
_DEADLINES=frozenset({'not_requested','unknown','within_schedule_only','after_schedule_only'})
_FIELDS=frozenset({'checked_at','depart_at','arrive_by','feed_sha256','feed_version','graph_sha256','candidate_scope_key','search_truncated','state','deadline_status','recommendation_key','schedule_best_key','disrupted_candidate_keys','source_timestamps','candidate_count','disrupted_candidates','deadline_fitting_candidates','checked_legs','unknown_legs','scope_key'})
_SCHEMA=(
    '''CREATE TABLE IF NOT EXISTS auto_commutes (
       name TEXT PRIMARY KEY, origin_id TEXT NOT NULL, destination_id TEXT NOT NULL,
       depart_time TEXT NOT NULL, arrive_by TEXT, revision TEXT NOT NULL UNIQUE,
       UNIQUE(name,revision), CHECK(origin_id!=destination_id))''',
    '''CREATE TABLE IF NOT EXISTS auto_commute_history (
       name TEXT NOT NULL, revision TEXT NOT NULL, checked_at INTEGER NOT NULL,
       summary TEXT NOT NULL, content_signature TEXT NOT NULL,
       PRIMARY KEY(name,revision,checked_at),
       FOREIGN KEY(name,revision) REFERENCES auto_commutes(name,revision) ON DELETE CASCADE)''',
)


def _name(v):
    if not isinstance(v,str) or not v.strip() or len(v)>100 or any(c in '<>' or unicodedata.category(c).startswith('C') for c in v):raise ValueError('Invalid named automatic commute.')
    return v.strip()

def _stop(v):
    if not isinstance(v,str) or not _TOKEN.fullmatch(v):raise ValueError('Choose an exact indexed bus stop.')
    return v

def _time(v,optional=False):
    if optional and v is None:return None
    if not isinstance(v,str) or not _TIME.fullmatch(v):raise ValueError('Commute times must be HH:MM in local India time.')
    return v

def _revision(v):
    if not isinstance(v,str) or not _REV.fullmatch(v):raise ValueError('Invalid saved automatic commute revision.')
    return v

def _digest(v,optional=False):
    if optional and v is None:return None
    if not isinstance(v,str) or not _DIGEST.fullmatch(v):raise ValueError('Invalid derived evidence digest.')
    return v.lower()

def _stamp(v,maximum=2**63-1):
    if type(v) is not int or not 0<v<=maximum:raise ValueError('Invalid derived check timestamp.')
    return v

def _count(v,maximum):
    if type(v) is not int or not 0<=v<=maximum:raise ValueError('Invalid derived evidence count.')
    return v

def _instant(v,optional=False):
    if optional and v is None:return None
    try:
        if isinstance(v,str):
            if not _DATED_ISO.fullmatch(v):raise ValueError
            v=datetime.fromisoformat(v)
        if not isinstance(v,datetime) or v.utcoffset() is None:raise ValueError
        return v.astimezone(IST)
    except (ValueError,TypeError,OverflowError,OSError):raise ValueError('Expected an exact dated timezone-aware commute instant.') from None

def _dated(depart,deadline):
    a,b=_instant(depart),_instant(deadline,True)
    if b is not None and (b<=a or b-a>timedelta(hours=24)):raise ValueError('Arrival deadline must follow departure within a day.')
    return a.isoformat(),b.isoformat() if b is not None else None

def _encode(v):return json.dumps(v,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)

def scope_key(revision,depart_at,arrive_by=None):
    """Opaque revision and exact dated timing binding, never raw stop IDs."""
    revision=_revision(revision);a,b=_dated(depart_at,arrive_by)
    return sha256(_encode([revision,a,b]).encode('ascii')).hexdigest()

def _path(db):
    if str(db)==':memory:':raise ValueError('Named automatic commute memory requires a persistent database.')
    return Path(db).expanduser()

@contextmanager
def _read(db):
    path=_path(db)
    if not path.is_file():yield None;return
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as c:
        c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');yield c

@contextmanager
def _write(db,create=False):
    path=_path(db)
    if create:
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700);cx=sqlite3.connect(path,timeout=10)
    elif path.is_file():cx=sqlite3.connect(path.resolve().as_uri()+'?mode=rw',uri=True,timeout=10)
    else:yield None;return
    with closing(cx) as c:
        c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');c.execute('PRAGMA secure_delete=ON')
        with c:
            c.execute('BEGIN IMMEDIATE')
            if create:
                for sql in _SCHEMA:c.execute(sql)
            yield c

def _table(c,name):
    return c is not None and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone() is not None

def _select(c,name):
    return c.execute('SELECT name,origin_id,destination_id,depart_time,arrive_by,revision FROM auto_commutes WHERE name=?',(name,)).fetchone() if _table(c,'auto_commutes') else None

def _profile(row):
    if row is None:return None
    try:
        n,a,b,t,d,r=(_name(row['name']),_stop(row['origin_id']),_stop(row['destination_id']),_time(row['depart_time']),_time(row['arrive_by'],True),_revision(row['revision']))
        if a==b or n!=row['name'] or d==t:return None
        return {'name':n,'origin_id':a,'destination_id':b,'depart_time':t,'arrive_by':d,'revision':r}
    except (ValueError,TypeError,KeyError,IndexError):return None

def save(db,name,origin_id,destination_id,depart_time,arrive_by=None,*,expected_revision=None):
    n,a,b,t,d=_name(name),_stop(origin_id),_stop(destination_id),_time(depart_time),_time(arrive_by,True)
    if a==b or d==t:raise ValueError('Choose distinct stops and an arrival time different from departure.')
    if expected_revision is not None:
        expected_revision=_revision(expected_revision)
        # A stale edit must not create a database or migrate a legacy file.
        with _read(db) as c:
            old=_select(c,n)
            if old is None or old['revision']!=expected_revision:raise ValueError('Saved automatic commute changed; refresh before editing.')
    with _write(db,create=True) as c:
        old=_select(c,n);profile=_profile(old)
        if expected_revision is not None and (old is None or old['revision']!=expected_revision):raise ValueError('Saved automatic commute changed; refresh before editing.')
        if profile is not None and (profile['origin_id'],profile['destination_id'],profile['depart_time'],profile['arrive_by'])==(a,b,t,d):return profile
        if old is not None and expected_revision is None:raise ValueError('An existing automatic commute requires its current revision before editing.')
        if old is None and c.execute('SELECT COUNT(*) FROM auto_commutes').fetchone()[0]>=MAX_PROFILES:raise ValueError('Maximum saved automatic commutes reached.')
        revision=uuid4().hex
        if old is not None:c.execute('DELETE FROM auto_commute_history WHERE name=?',(n,))
        c.execute('''INSERT INTO auto_commutes VALUES (?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET
            origin_id=excluded.origin_id,destination_id=excluded.destination_id,depart_time=excluded.depart_time,
            arrive_by=excluded.arrive_by,revision=excluded.revision''',(n,a,b,t,d,revision))
        return _profile(_select(c,n))

def get(db,name):
    with _read(db) as c:return _profile(_select(c,_name(name)))

def list_profiles(db):
    with _read(db) as c:
        if not _table(c,'auto_commutes'):return []
        return [p for row in c.execute('SELECT name,origin_id,destination_id,depart_time,arrive_by,revision FROM auto_commutes ORDER BY name LIMIT ?',(MAX_PROFILES,)) if (p:=_profile(row)) is not None]

def forget(db,name,expected_revision=None):
    n=_name(name)
    if expected_revision is not None:expected_revision=_revision(expected_revision)
    with _read(db) as c:
        if _select(c,n) is None:return False
    with _write(db) as c:
        if not _table(c,'auto_commutes'):return False
        row=_select(c,n)
        if row is None or (expected_revision is not None and row['revision']!=expected_revision):return False
        if _table(c,'auto_commute_history'):c.execute('DELETE FROM auto_commute_history WHERE name=?',(n,))
        return c.execute('DELETE FROM auto_commutes WHERE name=?',(n,)).rowcount==1

def sanitize_summary(summary,revision):
    """Reject unexpected fields, rather than silently keeping or dropping them."""
    revision=_revision(revision)
    if not isinstance(summary,dict) or set(summary)!=_FIELDS:raise ValueError('Invalid derived automatic commute summary fields.')
    checked=_stamp(summary['checked_at']);a,b=_dated(summary['depart_at'],summary['arrive_by'])
    if _digest(summary['scope_key'])!=scope_key(revision,a,b):raise ValueError('Derived check is not bound to this saved revision and date.')
    version=summary['feed_version']
    if not isinstance(version,str) or not _VERSION.fullmatch(version):raise ValueError('Invalid bus source version.')
    partial,state,deadline=summary['search_truncated'],summary['state'],summary['deadline_status']
    if type(partial) is not bool or not isinstance(state,str) or state not in _STATES or not isinstance(deadline,str) or deadline not in _DEADLINES:raise ValueError('Invalid derived automatic commute state.')
    if (b is None and deadline not in ('not_requested','unknown')) or (b is not None and deadline=='not_requested'):raise ValueError('Derived deadline status contradicts the dated scope.')
    count=_count(summary['candidate_count'],3);disrupted=_count(summary['disrupted_candidates'],count);fitting=_count(summary['deadline_fitting_candidates'],count)
    checked_legs=_count(summary['checked_legs'],count*2);unknown_legs=_count(summary['unknown_legs'],count*2)
    keys=summary['disrupted_candidate_keys']
    if not isinstance(keys,list) or len(keys)!=disrupted:raise ValueError('Invalid disrupted candidate digest list.')
    keys=sorted(_digest(k) for k in keys)
    if len(set(keys))!=len(keys):raise ValueError('Duplicate disrupted candidate digest.')
    rec=_digest(summary['recommendation_key'],True);best=_digest(summary['schedule_best_key'],True)
    if rec in keys or (count==0 and (rec is not None or best is not None)) or (count>0 and best is None):raise ValueError('Derived recommendation contradicts candidate scope.')
    timestamps=summary['source_timestamps']
    if not isinstance(timestamps,dict) or not set(timestamps)<={'vehicle_positions','trip_updates'}:raise ValueError('Invalid derived source timestamp fields.')
    timestamps={k:_stamp(v,min(2**63-1,checked+30)) for k,v in timestamps.items()}
    if any(checked-v>90 for v in timestamps.values()):raise ValueError('Derived source timestamp is stale for its check.')
    return {'checked_at':checked,'depart_at':a,'arrive_by':b,'feed_sha256':_digest(summary['feed_sha256']),'feed_version':version,
            'graph_sha256':_digest(summary['graph_sha256'],True),'candidate_scope_key':_digest(summary['candidate_scope_key']),
            'search_truncated':partial,'state':state,'deadline_status':deadline,'recommendation_key':rec,'schedule_best_key':best,
            'disrupted_candidate_keys':keys,'source_timestamps':timestamps,'candidate_count':count,'disrupted_candidates':disrupted,
            'deadline_fitting_candidates':fitting,'checked_legs':checked_legs,'unknown_legs':unknown_legs,'scope_key':scope_key(revision,a,b)}

def _signature(revision,summary):return sha256(_encode([revision,summary]).encode('ascii')).hexdigest()

def _history_row(row,revision):
    try:
        if row['revision']!=revision or not isinstance(row['summary'],str) or len(row['summary'])>8192:return None
        value=sanitize_summary(json.loads(row['summary']),revision)
        if value['checked_at']!=row['checked_at'] or row['summary']!=_encode(value) or row['content_signature']!=_signature(revision,value):return None
        return {'checked_at':value['checked_at'],'summary':value}
    except (TypeError,ValueError,KeyError,IndexError,OverflowError,RecursionError):return None

def _comparison(old,new):
    result={'comparable':False,'changed':False,'scope_changed':False,'recommendation_changed':False,'evidence_changed':False}
    if old is None:return {**result,'note':'Check remembered as a baseline; no earlier comparable record.'}
    fields=('scope_key','depart_at','arrive_by','feed_sha256','feed_version','graph_sha256','candidate_scope_key','candidate_count','search_truncated')
    if any(old[k]!=new[k] for k in fields):return {**result,'scope_changed':True,'note':'Dated sample, source or bounded candidate scope changed; checks are not comparable.'}
    prev,now=old['source_timestamps'],new['source_timestamps']
    if any(now[k]<prev[k] for k in prev.keys()&now.keys()):return {**result,'note':'A source timestamp moved backwards; no newer service change is established.'}
    if ('trip_updates' in prev and now.get('trip_updates')==prev['trip_updates']
            and old['disrupted_candidate_keys']!=new['disrupted_candidate_keys']):
        return {**result,'note':'The same trip update timestamp gave conflicting disruption reports. Check again for a newer report.'}
    rec=old['recommendation_key']!=new['recommendation_key']
    evidence=any(old[k]!=new[k] for k in ('state','deadline_status','disrupted_candidate_keys','checked_legs','unknown_legs'))
    result.update(comparable=True,changed=rec or evidence,recommendation_changed=rec,evidence_changed=evidence)
    if set(old['disrupted_candidate_keys'])-set(new['disrupted_candidate_keys']):note='An earlier provider disruption report is no longer confirmed in this check; this does not establish restored service.'
    elif rec or evidence:note='Derived recommendation or evidence differs from an earlier comparable check; actual service remains unverified.'
    else:note='Check remembered; the derived recommendation and evidence state are unchanged.'
    return {**result,'note':note}

def record(db,name,revision,summary):
    n,r=_name(name),_revision(revision);value=sanitize_summary(summary,r);checked=value['checked_at']
    skip={'recorded':False,'comparable':False,'changed':False,'scope_changed':False,'recommendation_changed':False,'evidence_changed':False}
    with _read(db) as c:
        profile=_profile(_select(c,n))
        if profile is None or not _table(c,'auto_commute_history') or profile['revision']!=r:return {**skip,'note':'Saved automatic commute missing or changed; observation ignored.'}
    with _write(db) as c:
        profile=_profile(_select(c,n))
        if profile is None or not _table(c,'auto_commute_history') or profile['revision']!=r:return {**skip,'note':'Saved automatic commute missing or changed; observation ignored.'}
        previous=c.execute("SELECT revision,checked_at,summary,content_signature FROM auto_commute_history WHERE name=? AND revision=? AND typeof(checked_at)='integer' AND checked_at>0 ORDER BY checked_at DESC LIMIT 1",(n,r)).fetchone()
        if previous is not None and checked<=previous['checked_at']:return {**skip,'note':'Older or repeated check ignored.'}
        old=_history_row(previous,r) if previous is not None else None
        change=_comparison(old['summary'] if old else None,value)
        c.execute('INSERT INTO auto_commute_history VALUES (?,?,?,?,?)',(n,r,checked,_encode(value),_signature(r,value)))
        c.execute('''DELETE FROM auto_commute_history WHERE name=? AND revision=? AND checked_at NOT IN
          (SELECT checked_at FROM auto_commute_history WHERE name=? AND revision=? AND typeof(checked_at)='integer' AND checked_at>0 ORDER BY checked_at DESC LIMIT ?)''',(n,r,n,r,MAX_HISTORY))
        return {'recorded':True,**change}

def history(db,name,revision):
    n,r=_name(name),_revision(revision)
    with _read(db) as c:
        profile=_profile(_select(c,n))
        if profile is None:return []
        if profile['revision']!=r:raise ValueError('Saved automatic commute revision has changed.')
        if not _table(c,'auto_commute_history'):return []
        rows=c.execute("SELECT revision,checked_at,summary,content_signature FROM auto_commute_history WHERE name=? AND revision=? AND typeof(checked_at)='integer' AND checked_at>0 ORDER BY checked_at DESC LIMIT ?",(n,r,MAX_HISTORY))
        return [value for row in rows if (value:=_history_row(row,r)) is not None]


def history_with_discarded(db,name,revision):
    """Bounded agent-only history and rejected-record count; never write.

    Unlike the legacy history list, keep aggregate visibility of invalid
    stored records for this *exact* saved revision. The retrieval agent can
    then suppress a comparison rather than assume the latest valid row is
    necessarily the latest dated check. No raw malformed row is returned.
    An over-budget table is unavailable rather than arbitrarily sampled.
    """
    n,r=_name(name),_revision(revision)
    with _read(db) as c:
        profile=_profile(_select(c,n))
        if profile is None:return {"rows":[],"discarded_count":0}
        if profile["revision"]!=r:raise ValueError("Saved automatic commute revision has changed.")
        if not _table(c,"auto_commute_history"):return {"rows":[],"discarded_count":0}
        rows=c.execute(
            "SELECT revision,CASE WHEN typeof(checked_at)='integer' THEN checked_at ELSE NULL END AS checked_at,"
            "CASE WHEN typeof(summary)='text' AND length(summary)<=8192 THEN summary ELSE NULL END AS summary,"
            "CASE WHEN typeof(content_signature)='text' AND length(content_signature)=64 "
            "THEN content_signature ELSE NULL END AS content_signature FROM auto_commute_history "
            "WHERE name=? AND revision=? ORDER BY auto_commute_history.checked_at DESC LIMIT ?",
            (n,r,MAX_HISTORY+1)).fetchall()
        if len(rows)>MAX_HISTORY:return None
        valid=[]
        for row in rows:
            if type(row["checked_at"]) is not int or row["checked_at"]<=0:
                continue
            value=_history_row(row,r)
            if value is not None:valid.append(value)
        return {"rows":valid,"discarded_count":len(rows)-len(valid)}
