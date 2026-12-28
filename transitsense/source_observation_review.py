"""Offline consistency review of a V11 fixed-source aggregate sampler report.

No source requests, tracking, raw records, or memory. Validates reported
envelope/accounting, not whether an observation actually occurred.
"""
from __future__ import annotations
from hashlib import sha256
import json

from .source_observability import summarize
from .source_health import canonical_epoch

_EXPECTED_VERSION_TAG=sha256(b'20260901').hexdigest()
_METHOD=("Explicit fixed-source aggregate observation. Each completed sample attempts status, positions "
         "and trip updates once; samples are separated by at least 46 seconds after completion. "
         "Neither provider health nor a static route association establishes actual service, boarding or ETA.")
_ENVELOPE={'method','samples_requested','samples_completed','minimum_interval_seconds',
           'source_attempts','request_outcomes','observability'}
_FIELDS={'status':'provider','positions':'positions','trip_updates':'trip_updates'}
_GENERATIONS=('forward','repeated','nonmonotonic','not_accepted')
_SCOPE=('Consistency check of a previously produced aggregate report, not authentication of a real '
        'source request, real service, fleet coverage, position accuracy, boarding or ETA.')
_RATIOS=('Each sample exposes separate denominators. Publisher-wide fresh timestamp rows divide by '
         'publisher-wide payload row total, including invalid/deleted rows. Matching '
         'Hyderabad index associations divide by qualifying area observations after mapper filtering, '
         'not statewide rows. Zero denominators are undefined; rejected evidence is not zero. '
         'Repeated generations and repeated buses are not unique vehicle counts.')

class ReviewError(ValueError):
    """Fixed safe failure label only."""


def _fail(label):
    raise ReviewError(label)


def _canonical(value):
    try:return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)
    except (TypeError,ValueError,RecursionError):_fail('malformed_report')


def _ratio(numerator,denominator):
    # Exact numerator and denominator remain available; no percent rounding
    # ambiguity or denominator substitution. Zero is meaningful only with
    # an accepted nonempty denominator.
    return {'numerator':numerator,'denominator':denominator,
            'percent':round(100*numerator/denominator,2) if denominator else None}


def _row_ratio(record,endpoint):
    feed=record[endpoint]
    if feed['state']!='accepted':return None
    return _ratio(feed['entity_counts']['fresh'],feed['entity_counts']['total'])


def _identity_ratio(record):
    area=record['hyderabad']
    if (record['positions']['state']!='accepted' or area['state']!='fresh_observations'
            or area['version_match'] is not True):return None
    ids=area['route_identity_counts']
    return _ratio(ids['reported_route']+ids['indexed_trip_route'],area['qualifying_observations'])


def _generation(record,endpoint,highwater):
    feed=record[endpoint]
    if feed['state']!='accepted':return 'not_accepted'
    stamp=record['checked_at']-feed['header_age_seconds']
    if canonical_epoch(stamp) is None:_fail('invalid_accepted_generation')
    prev=highwater.get(endpoint)
    if prev is None or stamp>prev:
        highwater[endpoint]=stamp;return 'forward'
    return 'repeated' if stamp==prev else 'nonmonotonic'


def review(report):
    """Recompute series and envelope consistency; output fixed aggregate fields."""
    if not isinstance(report,dict) or set(report)!=_ENVELOPE or report['method']!=_METHOD:
        _fail('wrong_report_schema')
    n=report['samples_requested']
    if (type(n) is not int or not 1<=n<=3 or type(report['samples_completed']) is not int
            or report['samples_completed']!=n or type(report['source_attempts']) is not int
            or report['source_attempts']!=3*n or type(report['minimum_interval_seconds']) is not int
            or report['minimum_interval_seconds']!=46):
        _fail('sample_budget_mismatch')
    obs=report['observability']
    if not isinstance(obs,dict) or not isinstance(obs.get('records'),list) or len(obs['records'])!=n:
        _fail('wrong_record_count')
    try:recomputed=summarize(obs['records'])
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        _fail('invalid_aggregate_records')
    if _canonical(recomputed)!=_canonical(obs):
        _fail('derived_series_mismatch')
    records=recomputed['records']
    outcomes=report['request_outcomes']
    if not isinstance(outcomes,list) or len(outcomes)!=n:_fail('attempt_count_mismatch')
    highwater={}
    stats={endpoint:dict.fromkeys(_GENERATIONS,0) for endpoint in ('positions','trip_updates')}
    breakdown={endpoint:{'returned':0,'unavailable':0} for endpoint in _FIELDS}
    rows=[]
    for i,(r,o) in enumerate(zip(records,outcomes),1):
        if r['index_version_sha256']!=_EXPECTED_VERSION_TAG:_fail('local_index_scope_mismatch')
        if r['hyderabad']['state']=='fresh_observations' and r['hyderabad']['matched_route_observations']!=0:
            _fail('selected_route_scope_mismatch')
        if not isinstance(o,dict) or set(o)!=set(_FIELDS):_fail('invalid_attempt_outcomes')
        for key,field in _FIELDS.items():
            value=o[key]
            if not isinstance(value,str) or value not in ('returned','unavailable'):_fail('invalid_attempt_outcomes')
            state=r[field]['state']
            if state=='not_requested' or (state=='unavailable')!=(value=='unavailable'):
                _fail('attempt_diagnostic_mismatch')
            breakdown[key][value]+=1
        states={}
        for endpoint in stats:
            g=_generation(r,endpoint,highwater);stats[endpoint][g]+=1;states[endpoint]=g
        rows.append({'sample':i,'source_health_state':r['source_status'],
                     'provider_state':r['provider']['state'],
                     'position_state':r['positions']['state'],
                     'trip_update_state':r['trip_updates']['state'],
                     'position_generation':states['positions'],'trip_update_generation':states['trip_updates'],
                     'position_row_freshness':_row_ratio(r,'positions'),
                     'trip_update_row_freshness':_row_ratio(r,'trip_updates'),
                     'hyderabad_identity_state':r['hyderabad']['identity_state'],
                     'hyderabad_index_association':_identity_ratio(r)})
    # Wall-clock stamps were recorded, monotonic interval telemetry was not.
    # Do not claim that an arbitrary report proves provider request timing.
    gaps=[b['completed_at']-a['completed_at'] for a,b in zip(records,records[1:])]
    return {'status':'passed','samples':n,'reported_source_attempts':3*n,
            'attempt_outcomes':breakdown,'generation_counts':stats,
            'wall_completion_gaps_seconds':gaps,
            'wall_gaps_below_declared_interval':sum(x<46 for x in gaps),
            'monotonic_request_interval_independently_verified':False,
            'sample_diagnostics':rows,
            'scope_note':_SCOPE,'denominator_note':_RATIOS,
            'generation_note':'Forward is the first or strictly newer accepted header per endpoint; repeated or rolled-back generations do not form independent samples of fleet/service. A gap is not a measured feed latency.'}
