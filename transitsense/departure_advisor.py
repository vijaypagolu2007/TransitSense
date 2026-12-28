"""Bounded schedule-only comparisons for a fixed saved Bus + Walk profile."""
from datetime import datetime, timedelta
from time import monotonic as _clock
from .routing import IST
from .map_geometry import inside_bbox
from .departure_advisor_policy import summarize

OFFSETS = (0, 15, 30)
BUDGET_SECONDS = 25
NOTE = ('Only three sampled schedule departures, not the latest possible or a safe/guaranteed departure. '
        'The arrival deadline is fixed; no live service is checked. Unverified landmark-to-point gaps '
        'are excluded from the mapped journey and its buffer.')
SLOT_STATES = {'fits_schedule','estimated_late','no_supported_option','partial_no_option','unknown'}


def _moment(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if not isinstance(value,datetime) or value.utcoffset() is None:
            return None
        return value.astimezone(IST)
    except (ValueError,OverflowError,OSError,TypeError):
        return None


def _point(value):
    if not isinstance(value,dict) or not inside_bbox(value.get('lat'),value.get('lon')):return None
    return value['lat'],value['lon']


def compare(profile,base_depart,deadline,planner,guard,*,monotonic=None):
    """Request-scoped comparison; callbacks must not save, fetch, or use a model.

    The trusted planner is called at most three times. Its own search remains
    bounded; the outer timer is a soft budget checked before each next search,
    not a claim that an in-progress search can be interrupted. The guard must
    verify the exact saved revision and is rechecked before and after every call.
    """
    base, by = _moment(base_depart), _moment(deadline)
    transfers = profile.get('bus_transfers') if isinstance(profile,dict) else None
    start_point=_point(profile.get("origin")) if isinstance(profile,dict) else None
    end_point=_point(profile.get("destination")) if isinstance(profile,dict) else None
    if (not start_point or not end_point or start_point==end_point or not isinstance(profile,dict) or profile.get('network')!='bus_only'
            or type(transfers) is not int or transfers not in (0,1)
            or base is None or by is None or base>=by or by-base>timedelta(hours=24)):
        raise ValueError('Choose a saved Bus + Walk profile and later arrival deadline within one day.')
    try:
        samples = [(n,base+timedelta(minutes=n)) for n in OFFSETS]
    except OverflowError:
        raise ValueError('Departure comparison date is outside the supported range.') from None
    shared={'depart_at':base.isoformat(),'arrive_by':by.isoformat(),'network':'bus_only',
            'bus_transfers':transfers,'note':NOTE}
    def changed():
        return {**shared,'status':'scope_changed','slots':[],
                'latest_sampled_fit_index':None,'coverage_partial':True}
    def valid_guard():
        try:
            return guard() is True
        except Exception:
            return False
    clock = _clock if monotonic is None else monotonic
    begun = clock()
    scope = None
    slots=[]
    for offset, depart in samples:
        if not valid_guard():
            return changed()
        row={'offset_minutes':offset,'depart_at':depart.isoformat()}
        if depart>=by:
            slots.append({**row,'status':'not_checked_after_deadline','search_partial':False,
                          'reason':'This sampled departure is at or after the fixed arrival deadline.'})
            continue
        if clock()-begun>=BUDGET_SECONDS:
            slots.append({**row,'status':'not_checked_budget','search_partial':True,
                          'reason':'The bounded comparison budget expired before this search.'})
            continue
        try:
            result=planner(depart,by)
        except Exception:
            result=None
        if not valid_guard():
            return changed()
        # A successful result must reflect the exact scope requested, not a
        # stale response, changed transfer preference or live check.
        if isinstance(result,dict) and (result.get('network')!='bus_only'
                or type(result.get('bus_transfers')) is not int
                or result.get('bus_transfers')!=transfers
                or _moment(result.get('depart_at'))!=depart
                or _moment(result.get('arrive_by'))!=by
                or result.get('live_requested') is not False
                or _point(result.get('origin'))!=start_point or _point(result.get('destination'))!=end_point):
            return changed()
        try:
            summary, observed_scope = summarize(result,depart,by,transfers)
        except Exception:
            summary, observed_scope = None,None
        if observed_scope is not None:
            if scope is not None and scope!=observed_scope:
                return changed()
            scope=observed_scope
        if (observed_scope is None or not isinstance(summary,dict)
                or summary.get('status') not in SLOT_STATES):
            summary={'status':'unknown','search_partial':True,
                     'reason':'A valid comparable local schedule result was unavailable.'}
        # The pure summarizer returns only allowlisted derived fields.
        safe = {key:summary[key] for key in ('status','reason','arrival_latest','buffer_seconds','transfers','route_numbers')
                if key in summary and summary[key] is not None}
        safe['search_partial'] = summary.get('search_partial') is not False or summary.get('status')=='unknown'
        slots.append({**row,**safe})
    if not valid_guard():
        return changed()
    fits=[i for i,row in enumerate(slots) if row['status']=='fits_schedule']
    return {**shared,'status':'ok','slots':slots,'latest_sampled_fit_index':max(fits) if fits else None,
            'coverage_partial':any(row['search_partial'] or row['status'] in ('unknown','partial_no_option','not_checked_budget') for row in slots)}
