"""Bounded schedule-only stress comparison of already verified auto-bus options.

This is not a delay forecast. No new itinerary, provider/model request, memory
or live recommendation. Each hypothetical delay is applied once at the
arrival of each bus leg; the next bus's published boarding time stays fixed.
"""
from datetime import timedelta
from . import auto_transfer_decisions as policy

DELAY_MINUTES = (0, 5, 10, 15)
NOTE = ("Hypothetical equal arrival delays on each bus leg, not predicted or "
        "observed delays. Next bus departures stay at published times. The "
        "existing mapped walk, gap allowance and connection minimum are unchanged. "
        "A fitting option is only a conditional schedule estimate; actual service "
        "and boarding remain unknown. Only the returned bounded options are compared.")


def _invalid():
    return {"status":"invalid_static_scope","options":[],"scenarios":[],
            "search_partial":True,"timing_scope":"hypothetical_schedule_only","note":NOTE}


def compare(planned):
    """Use only a trusted fresh local schedule planner result.

    The caller must independently verify the index, directed graph proof and
    exact dated legs via the existing console path; never accept client plans.
    This helper recomputes all timing arithmetic with integer seconds and
    validates the same bounded candidate schema. Live evidence deliberately
    plays no role, even if a trusted plan includes an evidence decision.
    Return aggregate ordinal choices/slack only, not path/stop/trip identities.
    Do not use the conditional choice as a current service recommendation.
    """
    scope=policy._validated(planned)
    if scope is None:return _invalid()
    _,_,start,deadline,partial,candidates=scope
    if not candidates:
        return {"status":"partial_no_option" if partial else "no_supported_option",
                "options":[],"scenarios":[],"search_partial":partial,
                "timing_scope":"hypothetical_schedule_only","note":NOTE}
    try:
        options=[]
        for i,candidate in enumerate(candidates):
            journey=candidate["journey"]
            arrival=candidate["arrival"]
            # Strictly integral schedule arithmetic, no rounding a marginal
            # sub-second late connection into a supported one.
            margin=(deadline-arrival).total_seconds() if deadline is not None else None
            if margin is not None and not margin.is_integer():return _invalid()
            margin=int(margin) if margin is not None else None
            transfer=journey.get("transfer")
            if transfer is None:
                slack=None;walk=0
            else:
                interval=transfer["actual_connection_seconds"]
                required=transfer["min_total_seconds"]
                if type(interval) is not int or type(required) is not int or not 0<required<=interval:
                    return _invalid()
                slack=interval-required
                walk=transfer["mapped_walk_seconds"]
                if type(walk) is not int or not 0<walk<=required:return _invalid()
            options.append({"option":i+1,"mode":"direct_bus" if transfer is None else "walking_bus_change",
                            "scheduled_arrival":arrival.isoformat(),
                            "deadline_margin_seconds":margin,
                            "connection_extra_seconds":slack,"mapped_transfer_walk_seconds":walk})
        return _simulate(options,partial)
    except (TypeError,KeyError,ValueError,OverflowError,AttributeError):
        return _invalid()


def _simulate(options,partial):
    scenarios=[]
    for minutes in DELAY_MINUTES:
        delay=minutes*60
        rows=[];eligible=[]
        for row in options:
            # A direct bus gets one arrival delay; a transfer journey
            # gets that same delay on first arrival and final arrival,
            # not a made-up compounded travel delay.
            remaining=(row["connection_extra_seconds"]-delay
                       if row["connection_extra_seconds"] is not None else None)
            if remaining is not None and remaining<0:
                result={"option":row["option"],"status":"connection_requirement_not_met",
                        "remaining_connection_extra_seconds":remaining,
                        "conditional_arrival":None,"remaining_deadline_margin_seconds":None}
            else:
                arrival=policy.p._moment(row["scheduled_arrival"])+timedelta(seconds=delay)
                margin=(row["deadline_margin_seconds"]-delay if row["deadline_margin_seconds"] is not None else None)
                state="estimated_late" if margin is not None and margin<0 else (
                    "fits_conditional_schedule" if margin is not None else "no_deadline_requested")
                result={"option":row["option"],"status":state,
                        "remaining_connection_extra_seconds":remaining,
                        "conditional_arrival":arrival.isoformat(),
                        "remaining_deadline_margin_seconds":margin}
                if state!="estimated_late":
                    eligible.append((arrival,1 if row["mode"]=="direct_bus" else 2,row["option"]))
            rows.append(result)
        scenarios.append({"arrival_delay_minutes":minutes,"options":rows,
                          "conditional_earliest_option":min(eligible)[2] if eligible else None})
    return {"status":"ok","options":options,"scenarios":scenarios,
            "search_partial":partial,"timing_scope":"hypothetical_schedule_only","note":NOTE}
