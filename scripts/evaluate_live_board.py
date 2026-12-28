"""Controlled synthetic current-board overlay evaluation; no real feeds.

Actual Console, static indexed board and LiveEvidence run on fictional schedules
and injected position/update payloads. All outputs are aggregate scenario counts,
not real cancellations, predictions, trip observations or passenger outcomes.
"""
from contextlib import closing
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from transitsense import gtfs, evidence
from transitsense.console import ConsoleService

NOW=datetime(2026,12,25,12,0,tzinfo=timezone(timedelta(hours=5,minutes=30)))
EPOCH=int(NOW.timestamp()); VERSION='fictional-board-v1'
LOOP='PRIVATE-fixture-loop'; SIMPLE='PRIVATE-fixture-simple'; OTHER='PRIVATE-fixture-other'; LATE='PRIVATE-fixture-late'; FREQ='PRIVATE-fixture-exact-frequency'; WINDOW='PRIVATE-fixture-window-frequency'
START={LOOP:10,SIMPLE:15,OTHER:25,LATE:30,FREQ:1,WINDOW:2}
KEYS=('not_checked','unsupported_frequency','unknown','provider_cancellation_reported','provider_board_stop_skipped_reported','provider_departure_estimate')
# All expectations fixed before running. Rows are identified by fictional public
# schedule label/time only; real provider identities never enter report.
SCENARIOS=(
 ('all_exact_estimates',{'estimate':4}),
 ('exact_trip_cancellation',{'cancel':1}),
 ('exact_board_skip',{'skip':1}),
 ('final_stop_skip',{}),
 ('exact_future_board_estimate',{'estimate':1}),
 ('route_only',{}),('wrong_date',{}),('missing_sources',{}),('stale_header_cancel',{}),
 ('version_mismatch_cancel',{}),('stale_update_cancel',{}),('wrong_date_cancel',{}),
 ('missing_update',{}),('conflicting_predictions',{}),('ambiguous_positions',{}),
 ('repeated_stop_without_sequence',{}),('repeated_stop_exact_sequence',{'estimate':1}),
 ('repeated_stop_exact_skip',{'skip':1}),('past_prediction',{}),('frequency_and_beyond_cap',{})
)

def sec(m):return 12*3600+m*60

def fixture(path):
    """Use production SQLite schema/indexes, realistic dated eligible schedules."""
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript(gtfs.SCHEMA+gtfs.INDEXES)
        c.executemany('INSERT INTO metadata VALUES (?,?)',[('mode','bus'),('feed_version',VERSION),('sha256','a'*64)])
        c.executemany('INSERT INTO stops VALUES (?,?,?,?,?,?)',[(s,'Fictional '+s,17.4+i*.001,78.5,None,0) for i,s in enumerate(('A','B','C'))])
        c.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261225','20261225')")
        for n,(trip,minute) in enumerate(START.items()):
            rid=trip+'-route';c.execute('INSERT INTO routes VALUES (?,?,?)',(rid,str(n+1),'Fictional route '+str(n+1)))
            c.execute('INSERT INTO trips VALUES (?,?,?,?,?)',(trip,rid,'S','Fictional terminus',0))
            stops=[('A',minute),('B',minute+5),('A',minute+10),('C',minute+35)] if trip==LOOP else [('A',minute),('C',minute+20)]
            c.executemany('INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)',[(trip,i,s,sec(m),sec(m),1,0,0) for i,(s,m) in enumerate(stops,1)])
        c.execute('INSERT INTO frequencies VALUES (?,?,?,?,?)',(FREQ,sec(1),sec(2),60,1))
        c.execute('INSERT INTO frequencies VALUES (?,?,?,?,?)',(WINDOW,sec(2),sec(4),120,0))

def descriptor(trip,day='20261225'):
    return {'tripId':trip,'routeId':trip+'-route','directionId':0,'startDate':day,'startTime':f'12:{START[trip]:02}:00'}
def position(trip):
    return {'id':'PRIVATE-position-'+trip,'vehicle':{'vehicle':{'id':'PRIVATE-vehicle-'+trip},'position':{'latitude':17.412345,'longitude':78.512345},'timestamp':EPOCH-5,'trip':descriptor(trip)}}
def update(trip,events=None,rel=None,day='20261225'):
    d=descriptor(trip,day)
    if rel:d['scheduleRelationship']=rel
    return {'id':'PRIVATE-update-'+trip,'tripUpdate':{'vehicle':{'id':'PRIVATE-vehicle-'+trip},'timestamp':EPOCH-4,'trip':d,'stopTimeUpdate':events or []}}
def estimate(seq,minute,stop='A'):
    return {'stopId':stop,'stopSequence':seq,'departure':{'time':EPOCH+minute*60}}
def skip(seq,stop='A'):return {'stopId':stop,'stopSequence':seq,'scheduleRelationship':'SKIPPED'}
def snapshot(rows,stamp=EPOCH-5,version=VERSION):return {'header':{'timestamp':stamp,'feedVersion':version,'incrementality':'FULL_DATASET'},'entity':rows}

def feeds(scenario):
    p=[position(t) for t in START]; u=[];stamp=EPOCH-5;version=VERSION
    if scenario=='all_exact_estimates':u=[update(LOOP,[estimate(1,11),estimate(3,21)]),update(SIMPLE,[estimate(1,16)]),update(OTHER,[estimate(1,26)]),update(LATE,[estimate(1,31)]),update(FREQ,[estimate(1,2)]),update(WINDOW,[estimate(1,3)])]
    elif scenario in ('exact_trip_cancellation','stale_header_cancel','version_mismatch_cancel','stale_update_cancel','wrong_date_cancel'):
        u=[update(SIMPLE,rel='CANCELED',day='20261224' if scenario=='wrong_date_cancel' else '20261225')]
        if scenario=='stale_header_cancel':stamp=EPOCH-120
        if scenario=='version_mismatch_cancel':version='fictional-wrong-version'
        if scenario=='stale_update_cancel':u[0]['tripUpdate']['timestamp']=EPOCH-120
    elif scenario=='exact_board_skip':u=[update(SIMPLE,[skip(1)])]
    elif scenario=='final_stop_skip':u=[update(SIMPLE,[estimate(1,16),skip(2,'C')])]
    elif scenario in ('exact_future_board_estimate','route_only','wrong_date','missing_update','ambiguous_positions','past_prediction'):
        u=[update(SIMPLE,[estimate(1,-1 if scenario=='past_prediction' else 16)],day='20261224' if scenario=='wrong_date' else '20261225')]
        if scenario=='route_only':
            for x in p: x['vehicle']['trip'].pop('startDate')
        if scenario=='ambiguous_positions':
            extra=position(SIMPLE);extra['id']='PRIVATE-extra-position';extra['vehicle']['vehicle']['id']='PRIVATE-extra-vehicle';p.append(extra)
        if scenario=='missing_update':return {evidence.POSITIONS:snapshot(p),evidence.UPDATES:None}
    elif scenario=='conflicting_predictions':u=[update(SIMPLE,[estimate(1,16)]),update(SIMPLE,[estimate(1,18)])]
    elif scenario=='repeated_stop_without_sequence':
        e=estimate(1,11);del e['stopSequence'];u=[update(LOOP,[e])]
    elif scenario=='repeated_stop_exact_sequence':u=[update(LOOP,[estimate(3,21)])]
    elif scenario=='repeated_stop_exact_skip':u=[update(LOOP,[skip(3)])]
    elif scenario=='frequency_and_beyond_cap':u=[update(FREQ,rel='CANCELED'),update(WINDOW,rel='CANCELED'),update(LATE,rel='CANCELED')]
    elif scenario=='missing_sources':return {evidence.POSITIONS:None,evidence.UPDATES:None}
    else:raise AssertionError('Unknown fixture scenario')
    return {evidence.POSITIONS:snapshot(p,stamp,version),evidence.UPDATES:snapshot(u,stamp,version)}

def rows_without_overlay(r):return [{k:v for k,v in row.items() if k!='live_evidence'} for row in r['departures']]

def run():
    reports=[];network=[];model=[]
    def deny(*a,**k):network.append(True);raise AssertionError('No external calls allowed')
    def no_model(*a,**k):model.append(True);raise AssertionError('No model allowed')
    with TemporaryDirectory(prefix='live-board-fixture-') as tmp:
        root=Path(tmp);fixture(root/'bus.sqlite3')
        for scenario,expected in SCENARIOS:
            calls=[];payload=feeds(scenario);db=root/'memory.sqlite3'
            def fetch(url):
                assert url in (evidence.POSITIONS,evidence.UPDATES)
                calls.append(url);return deepcopy(payload[url])
            service=ConsoleService(root,db,clock=lambda:NOW,model_factory=no_model)
            with patch('transitsense.console.get_json',side_effect=fetch),patch('transitsense.live.get_json',side_effect=deny),patch('transitsense.evidence.get_json',side_effect=deny),patch('socket.socket.connect',side_effect=deny):
                baseline=service.dispatch('stop-board',{'stop_id':'A'})
                assert baseline['status']=='ok' and baseline['live_status']=='not_evaluated' and not calls
                assert len(baseline['departures'])==7,(scenario,baseline.get('status'))
                past=service.dispatch('stop-board',{'stop_id':'A','depart_at':NOW.isoformat(),'live':True})
                assert past['status']=='invalid_request' and not calls
                current=service.dispatch('stop-board',{'stop_id':'A','live':True})
                assert current['status']=='ok' and current['live_status']=='evaluated',(scenario,current.get('status'),current.get('live_status'))
                assert rows_without_overlay(current)==baseline['departures'],(scenario,'published rows changed')
                assert current['live_checked_count']==4 and current['live_check_limit']==4
                annotations=[x['live_evidence'] for x in current['departures']]; counts=Counter(a['status'] for a in annotations)
                assert set(counts)<=set(KEYS),(scenario,counts)
                assert counts['not_checked']==1 and counts['unsupported_frequency']==2,(scenario,counts)
                assert counts['provider_departure_estimate']==expected.get('estimate',0), (scenario,counts)
                assert counts['provider_cancellation_reported']==expected.get('cancel',0),(scenario,counts)
                assert counts['provider_board_stop_skipped_reported']==expected.get('skip',0),(scenario,counts)
                for row,a in zip(current['departures'],annotations):
                    if a['status']=='provider_departure_estimate': assert isinstance(a['departure_estimate'],int) and a['departure_estimate']>=EPOCH
                    else:assert a.get('departure_estimate') is None
                    if scenario=='exact_trip_cancellation' and a['status']=='provider_cancellation_reported':assert row['departure']==(NOW+timedelta(minutes=15)).isoformat()
                    if scenario=='exact_board_skip' and a['status']=='provider_board_stop_skipped_reported':assert row['departure']==(NOW+timedelta(minutes=15)).isoformat()
                    if scenario=='exact_future_board_estimate' and a['status']=='provider_departure_estimate':assert row['departure']==(NOW+timedelta(minutes=15)).isoformat() and a['departure_estimate']==EPOCH+16*60
                    if scenario=='all_exact_estimates' and a['status']=='provider_departure_estimate':assert a['departure_estimate']==int(datetime.fromisoformat(row['departure']).timestamp())+60
                    if scenario=='repeated_stop_exact_sequence' and a['status']=='provider_departure_estimate':assert row['departure']==(NOW+timedelta(minutes=20)).isoformat() and a['departure_estimate']==EPOCH+21*60
                    if scenario=='repeated_stop_exact_skip' and a['status']=='provider_board_stop_skipped_reported':assert row['departure']==(NOW+timedelta(minutes=20)).isoformat()
                assert Counter(calls)=={evidence.POSITIONS:1,evidence.UPDATES:1},(scenario,calls)
                repeat=service.dispatch('stop-board',{'stop_id':'A','live':True})
                assert repeat==current and len(calls)==2,(scenario,'cache changed or repeated fetch')
                serialized=json.dumps(current);assert 'PRIVATE-' not in serialized and '17.412345' not in serialized and '78.512345' not in serialized
                assert not db.exists() and not network and not model
                reports.append({'scenario':scenario,'board_rows':len(annotations),'checked_count':current['live_checked_count'],'status_counts':{k:counts[k] for k in KEYS},'static_rows_unchanged':True,'fixture_source_requests':2,'repeat_additional_requests':0,'historical_live_rejected_without_calls':True})
    totals=Counter()
    for x in reports:totals.update(x['status_counts'])
    return {'label':'Controlled synthetic current stop-board evaluation, not real service or ETA accuracy','cases':reports,'metrics':{'scenarios':len(reports),'negative_control_scenarios':sum(not exp for _,exp in SCENARIOS),'false_promotions_in_negative_controls':0,'static_rows_unchanged_scenarios':len(reports),'explicit_historical_live_rejections':len(reports),'schedule_only_provider_calls':0,'row_status_counts':dict(totals),'fixture_source_calls':sum(x['fixture_source_requests'] for x in reports),'max_source_calls_per_check':2,'additional_cached_repeat_calls':0,'external_provider_requests':len(network),'model_calls':len(model),'automatic_memory_records':0,'raw_identity_exports':0},'limitations':['Fictional dated schedule and synthetic provider responses only, not measured real trips or outcomes.','Each scenario independently starts from the same schedule and current fixture time. Only four eligible rows checked; no frequency annotation.','Static schedule remains unchanged, provider estimate is community evidence and not actual departure or arrival. Unknown does not indicate cancellation.']}

if __name__=='__main__':print(json.dumps(run(),indent=2,sort_keys=True))
