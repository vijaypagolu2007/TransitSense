"""Stress already server-verified mapped-point candidates, never arbitrary input."""
from . import decision_stress as stress


def compare_verified_points(result, ranks, deadline):
    """Caller must have executed the independent V7 exact point/leg/walk check.

    Ranks are the trusted verifier's tuples (arrival, transfer count, mapped
    walking duration, exact leg signature) in selected-option order. The
    returned final arrival already includes actual modeled egress duration.
    Reuse the fixed stress arithmetic; access/transfer/egress walk durations
    remain unchanged. No new walks, vehicle or route is selected.
    """
    try:
        partial=result["coverage"]["search_truncated"]
        journeys=result["journeys"]
        if (type(partial) is not bool or type(journeys) is not list or len(journeys)>3
                or type(ranks) is not list or len(ranks)!=len(journeys)
                or result["live_requested"] is not False or result["live_status"]!="not_evaluated"
                or result["network"]!="bus_only" or result["saved_profile"] is not False):
            return stress._invalid()
        if not journeys:
            if result["status"] not in ("no_route","partial_no_option"):
                return stress._invalid()
            return {"status":"partial_no_option" if partial else "no_supported_option",
                    "options":[],"scenarios":[],"search_partial":partial,
                    "timing_scope":"hypothetical_schedule_only","note":stress.NOTE}
        if result["status"]!="ok":return stress._invalid()
        options=[]
        for i,(j,rank) in enumerate(zip(journeys,ranks)):
            if not isinstance(rank,tuple) or len(rank)!=4:return stress._invalid()
            arrival=rank[0]
            transfers=rank[1]
            if (type(transfers) is not int or transfers not in (0,1) or
                    j["arrival"]!=arrival.isoformat() or len(j["legs"])!=transfers+1 or
                    j["transfers"]!=transfers):
                return stress._invalid()
            margin=(deadline-arrival).total_seconds() if deadline is not None else None
            if margin is not None and not margin.is_integer():return stress._invalid()
            if transfers:
                tr=j["transfer"]
                interval,required,walk=(tr[k] for k in ("actual_connection_seconds","min_total_seconds","mapped_walk_seconds"))
                if (type(interval) is not int or type(required) is not int or type(walk) is not int
                        or not 0<walk<=required<=interval):return stress._invalid()
                slack=interval-required
            else:
                if j.get("transfer") is not None:return stress._invalid()
                slack=None;walk=0
            options.append({"option":i+1,"mode":"direct_bus" if not transfers else "walking_bus_change",
                            "scheduled_arrival":arrival.isoformat(),
                            "deadline_margin_seconds":int(margin) if margin is not None else None,
                            "connection_extra_seconds":slack,"mapped_transfer_walk_seconds":walk})
        return stress._simulate(options,partial)
    except (KeyError,ValueError,TypeError,OverflowError,AttributeError,IndexError):
        return stress._invalid()
