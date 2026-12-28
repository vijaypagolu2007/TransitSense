"""Explicit bounded transient boarding-occurrence evidence; schedule is unchanged."""
from datetime import date,datetime
import re
from .live import BUS_MAX_AGE
from .evidence import POSITIONS,UPDATES,PREDICTION_HORIZON

LIVE_CHECK_LIMIT=4
DISPLAY_SECONDS=60
POSITIVE={"provider_departure_estimate","provider_cancellation_reported","provider_board_stop_skipped_reported"}
NOTE='Only the first four eligible dated non-frequency departures are checked against fresh community feeds; estimates and disruption reports are not verified service. Published schedule order and times are unchanged.'
NOTES={
 'not_checked':'Schedule only; not among the bounded live checks.',
 'unsupported_frequency':'Schedule only; no uniquely checkable dated frequency instance or supported occurrence.',
 'unknown':'Exact boarding evidence was not established; current service is unknown.',
 'provider_cancellation_reported':'Community provider reports this exact dated trip canceled or deleted; actual service is unverified.',
 'provider_board_stop_skipped_reported':'Community provider reports this exact boarding stop occurrence skipped; actual service is unverified.',
 'provider_departure_estimate':'Community provider estimate for this exact boarding occurrence; not a guaranteed departure.'}

def _epoch(value):
    if not isinstance(value,str):return None
    try:
        dt=datetime.fromisoformat(value)
        return int(dt.timestamp()) if dt.utcoffset() is not None else None
    except (ValueError,OverflowError,OSError):return None

def _positive(value):return type(value) is int and value>0

def _row(status,checked=None,prediction=None):
    out={'status':status,'note':NOTES[status]}
    if _positive(checked):out['checked_at']=checked
    if status=='provider_departure_estimate' and _positive(prediction):out['departure_estimate']=prediction
    return out

def _eligible(row,leg):
    if not isinstance(leg,dict) or row.get('timing_basis') not in ('schedule','schedule_approximate') or leg.get('timing_basis')!=row.get('timing_basis'):return False
    if any(not isinstance(leg.get(k),str) or not leg[k] for k in ('trip_id','route_id','from_stop_id','to_stop_id','service_date')):return False
    a,b=leg.get('from_sequence'),leg.get('to_sequence')
    if type(a) is not int or type(b) is not int or a>=b:return False
    try:
        if date.fromisoformat(leg['service_date']).isoformat()!=leg['service_date']:return False
    except ValueError:return False
    start,end=_epoch(leg.get('departure')),_epoch(leg.get('arrival'))
    return _positive(start) and _positive(end) and start<=end and start==_epoch(row.get('departure'))

def _fresh_pair(stamps,checked):
    return (isinstance(stamps,dict) and set(stamps)=={'vehicle_positions','trip_updates'} and all(_positive(s) and -30<=checked-s<=BUS_MAX_AGE for s in stamps.values()) and abs(stamps['vehicle_positions']-stamps['trip_updates'])<=BUS_MAX_AGE)

def _source_state(result,meta):
    """A fixed, non-identifying reason, not a provider message or service claim."""
    if not isinstance(result,dict):return 'unavailable'
    if (result.get('mode')!='bus' or result.get('static_feed_version')!=meta['feed_version']
            or result.get('static_sha256')!=meta['sha256'] or result.get('sources')!=[POSITIONS,UPDATES]):return 'unverified'
    details=result.get('source_details')
    if not isinstance(details,dict):return 'unverified'
    rows=[details.get(key) for key in ('vehicle_positions','trip_updates')]
    if any(not isinstance(row,dict) for row in rows):return 'unverified'
    states={row.get('status') for row in rows if isinstance(row.get('status'),str)}
    if 'malformed_source' in states:return 'malformed'
    if 'stale_or_future' in states:return 'stale_or_future'
    if 'unknown_source' in states:return 'unavailable'
    if states!={'fresh'}:return 'unverified'
    if any(row.get('version_matches') is not True or row.get('feed_version')!=meta['feed_version'] for row in rows):return 'version_unmatched'
    return 'fresh_pair'  # validated timestamp arithmetic separately


def _validated(result,leg,meta,now):
    checked=result.get('checked_at') if isinstance(result,dict) else None
    if not _positive(checked) or checked<now:return _row('unknown'),None,None
    unknown=_row('unknown',checked)
    if _source_state(result,meta)!='fresh_pair':return unknown,None,None
    stamps={}
    for key in ('vehicle_positions','trip_updates'):
        source=result['source_details'][key];ts=source.get('timestamp')
        if not _positive(ts) or type(source.get('age_seconds')) is not int or source['age_seconds']!=checked-ts:return unknown,None,None
        stamps[key]=ts
    if not _fresh_pair(stamps,checked):return unknown,None,None
    legs=result.get('legs')
    if not isinstance(legs,list) or len(legs)!=1 or not isinstance(legs[0],dict):return unknown,stamps,None
    item=legs[0]; status=item.get('status')
    if type(item.get('leg_index')) is not int or item['leg_index']!=0 or item.get('route_id')!=leg['route_id'] or result.get('status')!=status:return unknown,stamps,None
    count=item.get('matched_buses')
    if type(count) is not int or count<0:return unknown,stamps,None
    # Positive boarding/trip reports need a fresh *entity* floor too, not
    # only fresh feed headers. The floor stays private to this request.
    floor=item.get('minimum_evidence_timestamp')
    if not _positive(floor) or not -30<=checked-floor<=BUS_MAX_AGE:return unknown,stamps,None
    prediction=item.get('board_prediction'); alight=item.get('alight_prediction'); bp=item.get('board_status'); ap=item.get('alight_status')
    if status=='provider_cancellation_reported' and prediction is None and alight is None and bp is None and ap is None:return _row('provider_cancellation_reported',checked),stamps,floor
    if count>0 and status=='provider_stop_skipped_reported' and bp=='skipped' and prediction is None and alight is None and ap!='conflicting_or_ambiguous_stop_update':return _row('provider_board_stop_skipped_reported',checked),stamps,floor
    if count<=0 or status not in ('board_prediction_available','leg_prediction_available') or bp!='estimated' or not _positive(prediction) or not checked<=prediction<=checked+PREDICTION_HORIZON:return unknown,stamps,None
    if ap not in ('estimated','no_matching_stop_update','no_future_prediction','no_data'):return unknown,stamps,None
    if status=='leg_prediction_available':
        if ap!='estimated' or not _positive(alight) or not prediction<=alight<=checked+PREDICTION_HORIZON:return unknown,stamps,None
    elif alight is not None or ap=='estimated':return unknown,stamps,None
    return _row('provider_departure_estimate',checked,prediction),stamps,floor

def annotate(board,candidates,conn,engine,now_epoch,*,completion_clock=None):
    """Use one request-local LiveEvidence engine; never save raw payloads or change board order."""
    out=dict(board);rows=board.get('departures')
    # Error payload from invalid local stop remains the original public error.
    if board.get('status')=='invalid_request':return out
    out.update(live_status='not_evaluated',live_checked_count=0,live_check_limit=LIVE_CHECK_LIMIT,live_note=NOTE,
               live_valid_for_seconds=0,live_source_state='not_evaluated')
    out.pop('live_source_timestamps',None)
    if not isinstance(rows,list):return out
    copies=[dict(r,live_evidence=_row('not_checked')) for r in rows]
    out['departures']=copies
    if board.get('status')!='ok' or not isinstance(candidates,(list,tuple)) or len(rows)!=len(candidates) or not _positive(now_epoch):return out
    try:
        meta=dict(conn.execute('SELECT key,value FROM metadata'))
        version=meta.get('feed_version');digest=meta.get('sha256')
        if meta.get('mode')!='bus' or not isinstance(version,str) or not version or not isinstance(digest,str) or not re.fullmatch('[0-9a-fA-F]{64}',digest) or board.get('feed_version')!=version:return out
        meta={'mode':'bus','feed_version':version,'sha256':digest}
    except Exception:return out
    checks=0;verified=[];completion=now_epoch;source_states=[]
    for i,(r,leg) in enumerate(zip(copies,candidates)):
        if leg is None:
            r['live_evidence']=_row('unsupported_frequency')
            continue
        if not _eligible(r,leg):
            r['live_evidence']=_row('unknown')
            continue
        if checks>=LIVE_CHECK_LIMIT:continue
        if engine is None:
            out['live_source_state']='unavailable'
            r['live_evidence']=_row('unknown')
            continue
        checks+=1
        try:
            raw=engine.check('bus',{'legs':[leg],'evidence':meta},conn,include_freshness=True)
            item,stamps,floor=_validated(raw,leg,meta,now_epoch)
            state=_source_state(raw,meta)
            source_states.append('unverified' if state=='fresh_pair' and stamps is None else state)
        except Exception:item,stamps,floor=_row('unknown'),None,None;source_states.append('unavailable')
        r['live_evidence']=item
        completion=max(completion,item.get('checked_at',now_epoch))
        if stamps is not None:verified.append((i,stamps,floor))
    out['live_checked_count']=checks
    if checks:
        out['live_status']='evaluated'
        out['live_source_state']=source_states[0] if source_states and len(set(source_states))==1 else 'unverified'
    valid_clock=True
    if completion_clock is not None:
        try:
            final=completion_clock()
            valid_clock=_positive(final) and final>=completion
            if valid_clock:completion=final
        except Exception:valid_clock=False
    if verified:
        common=verified[0][1]
        unanimous=valid_clock and all(stamps==common for _,stamps,_ in verified) and _fresh_pair(common,completion)
        if unanimous:out['live_source_timestamps']=common
        # One request-local cached snapshot must remain fresh throughout the bounded evaluation.
        if not unanimous:out['live_source_state']='stale_or_future' if valid_clock and not _fresh_pair(common,completion) else 'unverified'
        for i,_,floor in verified:
            item=copies[i]['live_evidence'];pred=item.get('departure_estimate')
            if (not unanimous or (pred is not None and pred<=completion)
                    or (item['status'] in POSITIVE and (floor is None or completion>=floor+BUS_MAX_AGE))):
                copies[i]['live_evidence']=_row('unknown',item.get('checked_at') if valid_clock else None)
    # Relative server validity: cap at 60 seconds, exact entity/header age
    # and reported departure. Client must subtract request latency. Unknown
    # results are checked snapshots too; expiry never causes a new request.
    if checks and valid_clock:
        caps=[DISPLAY_SECONDS]
        if out.get('live_source_timestamps'):
            caps.extend(stamp+BUS_MAX_AGE-completion for stamp in out['live_source_timestamps'].values())
        for i,_,floor in verified:
            item=copies[i]['live_evidence']
            if item['status'] in POSITIVE:
                caps.append(floor+BUS_MAX_AGE-completion)
                if 'departure_estimate' in item:caps.append(item['departure_estimate']-completion)
        out['live_valid_for_seconds']=max(0,min(caps))
    return out
