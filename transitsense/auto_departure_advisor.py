"""Read-only departure samples for one saved automatic exact-stop commute.

The caller owns profile lookup, file-signature guard and trusted local planner.
The planner must use the *absolute* deadline provided, and disable live/model
and memory. It must never be a client-supplied callback or client evidence.
"""
from datetime import timedelta
from time import monotonic as _clock
from . import auto_commutes, auto_transfer_decisions as policy

OFFSETS = (0, 15, 30)
BUDGET_SECONDS = 25
NOTE = ('Only three sampled schedule departures; not the latest possible or a safe '
        'departure. Published estimates and connections are not live verification. '
        'The selected commute and its absolute arrival deadline remain fixed.')


def compare(profile, depart_at, arrive_by, planner, guard, *, monotonic=None):
    """Call the trusted local planner at most three times; return no raw route IDs.

    `guard()` must check the exact profile revision *and* all relevant source
    file signatures, including before the first search. The caller should also
    guard each planner call internally. Budget is soft between calls, not a
    timeout for an in-flight planner. Candidate fingerprints bind the validated
    dated option to source/path; later selection must replan and revalidate,
    never trust a fingerprint or prior snapshot as proof of current service.
    """
    try:
        if type(profile) is not dict:
            raise ValueError
        revision = auto_commutes._revision(profile['revision'])
        origin = auto_commutes._stop(profile['origin_id'])
        destination = auto_commutes._stop(profile['destination_id'])
        base = auto_commutes._instant(depart_at)
        deadline = auto_commutes._instant(arrive_by)
        saved_time = auto_commutes._time(profile['arrive_by'])
        if (origin == destination or not timedelta(0) < deadline-base <= timedelta(days=1)
                or deadline.strftime('%H:%M') != saved_time or deadline.second or deadline.microsecond):
            raise ValueError
        samples = [(offset, base + timedelta(minutes=offset)) for offset in OFFSETS]
    except (KeyError, ValueError, TypeError, OverflowError):
        raise ValueError('Choose a saved automatic commute and its exact dated deadline within one day.') from None
    shared = {'depart_at':base.isoformat(),'arrive_by':deadline.isoformat(),
              'revision':revision,'live_requested':False,'note':NOTE}
    def changed():
        return {**shared,'status':'scope_changed','slots':[],
                'latest_sampled_fit_index':None,'coverage_partial':True}
    def valid():
        try: return guard() is True
        except Exception: return False
    clock = _clock if monotonic is None else monotonic
    begun = clock()
    rows = []
    source_scope = None
    for offset, sample in samples:
        if not valid(): return changed()
        row = {'offset_minutes':offset, 'depart_at':sample.isoformat()}
        if sample >= deadline:
            rows.append({**row,'status':'not_checked_after_deadline','search_partial':False})
            continue
        if clock()-begun >= BUDGET_SECONDS:
            rows.append({**row,'status':'not_checked_budget','search_partial':True})
            continue
        try: result = planner(sample, deadline)
        except Exception: result = None
        if not valid(): return changed()
        unknown = {**row,'status':'unknown','search_partial':True}
        if not isinstance(result,dict):
            rows.append(unknown); continue
        # Successful or negative planner output must be scoped to these exact
        # dates and the explicit schedule-only action. Mismatch invalidates all
        # samples, not merely the current row.
        if result.get('status') in ('ok','no_route','partial_no_option'):
            if (result.get('depart_at') != sample.isoformat()
                    or result.get('arrive_by') != deadline.isoformat()
                    or result.get('live_requested') is not False):
                return changed()
        scope = policy._validated(result)
        if scope is None:
            rows.append(unknown); continue
        meta, graph, start, by, partial, candidates = scope
        observed = (meta['sha256'], meta['feed_version'], graph)
        if source_scope is not None and observed != source_scope: return changed()
        source_scope = observed
        if start != sample or by != deadline or any(c['endpoints'] != (origin,destination) for c in candidates):
            return changed()
        if not candidates:
            rows.append({**row,'status':'partial_no_option' if partial else 'no_supported_option',
                         'search_partial':partial})
            continue
        # Always recompute the choice from the validated static options; do
        # not trust returned selection/decision/live evidence fields.
        index, candidate = min(enumerate(candidates), key=lambda x: (x[1]['arrival'],len(x[1]['legs']),x[0]))
        margin = int((deadline-candidate['arrival']).total_seconds())
        routes = [leg.get('route_number') for leg in candidate['legs']]
        safe_routes = [r for r in routes if isinstance(r,str) and 0<len(r)<=40 and r.isprintable() and '<' not in r and '>' not in r]
        rows.append({**row,'status':'fits_schedule' if margin>=0 else 'estimated_late',
                     'search_partial':partial,'arrival_latest':candidate['arrival'].isoformat(),
                     'buffer_seconds':margin,'transfers':len(candidate['legs'])-1,
                     'candidate_index':index,'candidate_fingerprint':candidate['fingerprint'],
                     'scope_key':auto_commutes.scope_key(revision,sample,deadline),
                     'route_numbers':safe_routes})
    if not valid(): return changed()
    fits=[i for i,row in enumerate(rows) if row['status']=='fits_schedule']
    return {**shared,'status':'ok','slots':rows,'latest_sampled_fit_index':max(fits) if fits else None,
            'coverage_partial':any(row['search_partial'] for row in rows),
            'source_scope':({'feed_sha256':source_scope[0],'feed_version':source_scope[1],
                             'graph_sha256':source_scope[2]} if source_scope else None)}
