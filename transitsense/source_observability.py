"""Aggregate-only observations of bounded, completed TGSRTC source checks.

This module performs no requests and writes no data. Every record is an
allowlisted projection of a single completed map-check snapshot. Comparisons
are between observations, not individual vehicles, trips, fleet coverage,
service recovery, actual arrivals, or route availability.
"""
from __future__ import annotations

from hashlib import sha256
import re

from .source_health import canonical_epoch, MAX_ENTITIES, MAX_STATUS_SKEW, FUTURE_TOLERANCE
from .live import BUS_MAX_AGE

MAX_RECORDS=12
_MAX_EPOCH=253_402_300_799
_VERSION=re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_DIGEST=re.compile(r"[0-9a-f]{64}")
_PROVIDER_STATES=frozenset(("accepted","unavailable","malformed","unhealthy","stale","future_dated"))
_FEED_STATES=frozenset(("not_requested","unavailable","malformed","provider_rejected","stale","future_dated",
                        "out_of_sync","version_unknown","version_mismatch","accepted"))
_HEALTH=frozenset(("healthy","degraded","unavailable"))
_MAP_STATES=frozenset(("fresh_observations","stale_or_unavailable"))
_ACCOUNT=("total","invalid_or_deleted","fresh","stale","future_dated","missing_or_invalid_timestamp")
_IDENTITY=("reported_route","indexed_trip_route","unknown")
_RECORD_KEYS=frozenset(("schema","completed_at","checked_at","index_version_sha256","source_status","provider",
                        "positions","trip_updates","hyderabad"))
_PROVIDER_KEYS=frozenset(("state","feed_age_seconds","generated_age_seconds","static_version_match","optional_fields_rejected"))
_FEED_KEYS=frozenset(("state","header_age_seconds","version_match","entity_counts"))
_AREA_KEYS=frozenset(("state","feed_timestamp","version_match","qualifying_observations","matched_route_observations",
                      "other_indexed_route_observations","route_identity_counts","identity_state"))
_SCOPE="Bounded Hyderabad demo area; qualifying fresh position observations before marker cap. Repeated instances may be the same bus. No tracking, service availability, punctuality, fleet coverage or arrival accuracy established."
_STATEWIDE="Publisher-wide payload timestamp rows before geometry, identity or deduplication checks; not unique vehicles and not Hyderabad-only."
_COMPARE="Only adjacent completed checks with the same expected static index version, accepted matching position feeds and strictly increasing provider feed timestamps receive numeric deltas. Duplicate or older generations, unknown/mismatched identity and unavailable checks are not compared."


def _bad():
    raise ValueError("Malformed aggregate source observation")


def _mapping(value,required):
    if not isinstance(value,dict) or not required<=value.keys():_bad()
    return value


def _enum(value,choices):
    if not isinstance(value,str) or value not in choices:_bad()
    return value


def _epoch(value,optional=False):
    if value is None and optional:return None
    if type(value) is not int or canonical_epoch(value) is None:_bad()
    return value


def _age(value):
    if value is None:return None
    if type(value) is not int or not -_MAX_EPOCH<=value<=_MAX_EPOCH:_bad()
    return value


def _fresh(age):
    return age is not None and -FUTURE_TOLERANCE<=age<=BUS_MAX_AGE


def _flag(value):
    if value is not None and type(value) is not bool:_bad()
    return value


def _count(value,maximum=MAX_ENTITIES,optional=False):
    if value is None and optional:return None
    if type(value) is not int or not 0<=value<=maximum:_bad()
    return value


def _count_dict(value,keys):
    if not isinstance(value,dict) or set(value)!=set(keys):_bad()
    return {k:_count(value[k]) for k in keys}


def _provider(value):
    p=_mapping(value,_PROVIDER_KEYS)
    result={"state":_enum(p["state"],_PROVIDER_STATES),"feed_age_seconds":_age(p["feed_age_seconds"]),
            "generated_age_seconds":_age(p["generated_age_seconds"]),"static_version_match":_flag(p["static_version_match"]),
            "optional_fields_rejected":_count(p["optional_fields_rejected"],1_000_000)}
    if result["state"]=="accepted" and (not _fresh(result["feed_age_seconds"])
            or result["generated_age_seconds"] is not None and not _fresh(result["generated_age_seconds"])):_bad()
    return result


def _feed(value,provider):
    f=_mapping(value,_FEED_KEYS)
    result={"state":_enum(f["state"],_FEED_STATES),"header_age_seconds":_age(f["header_age_seconds"]),
            "version_match":_flag(f["version_match"]),"entity_counts":None}
    if result["state"]=="accepted":
        if (provider["state"]!="accepted" or result["version_match"] is not True
                or not _fresh(result["header_age_seconds"])
                or abs(result["header_age_seconds"]-provider["feed_age_seconds"])>MAX_STATUS_SKEW
                or provider["static_version_match"] is False):_bad()
        rows=_count_dict(f["entity_counts"],_ACCOUNT)
        if rows["total"]!=sum(rows[k] for k in _ACCOUNT[1:]):_bad()
        result["entity_counts"]=rows
    elif f["entity_counts"] is not None:_bad()
    # A rejected/incompatible endpoint cannot carry accepted statewide row
    # counts, even if an upstream status contains arbitrary other counters.
    if result["state"]=="not_requested" and (result["header_age_seconds"] is not None or result["version_match"] is not None):_bad()
    if result["state"]=="version_unknown" and result["version_match"] is not None:_bad()
    return result


def _health_state(provider,positions,updates):
    requested=[f for f in (positions,updates) if f["state"]!="not_requested"]
    accepted=[f for f in requested if f["state"]=="accepted"]
    if provider["state"]!="accepted" or requested and not accepted:return "unavailable"
    if (not requested or len(accepted)!=len(requested) or provider["optional_fields_rejected"]
            or any(f["entity_counts"]["fresh"]==0 for f in accepted)):return "degraded"
    return "healthy"


def _identity_state(map_state,match,total,basis):
    if map_state!="fresh_observations":return "observations_unavailable"
    if match is not True:return "identity_source_incompatible"
    if not total:return "no_qualifying_observations"
    linked=basis["reported_route"]+basis["indexed_trip_route"]
    if not linked:return "all_route_unknown"
    if basis["unknown"]:return "mixed_identity_coverage"
    return "all_observations_index_associated"


def _area(value,positions,checked):
    p=_mapping(value,_AREA_KEYS)
    state=_enum(p["state"],_MAP_STATES)
    stamp=_epoch(p["feed_timestamp"],True)
    match=_flag(p["version_match"])
    total=_count(p["qualifying_observations"],optional=True)
    selected=_count(p["matched_route_observations"],optional=True)
    other=_count(p["other_indexed_route_observations"],optional=True)
    basis=p["route_identity_counts"]
    if state=="fresh_observations":
        if (positions["state"] not in ("accepted","version_unknown","version_mismatch")
                or stamp is None or not _fresh(checked-stamp)
                or checked-stamp!=positions["header_age_seconds"]
                or total is None or selected is None or other is None):_bad()
        basis=_count_dict(basis,_IDENTITY)
        if sum(basis.values())!=total or selected+other!=basis["reported_route"]+basis["indexed_trip_route"]:_bad()
        if positions["state"]=="accepted":
            if match is not True or total>positions["entity_counts"]["fresh"]:_bad()
        elif match is not (False if positions["state"]=="version_mismatch" else None) or selected or other or basis["unknown"]!=total:_bad()
    else:
        if total is not None or selected is not None or other is not None or basis is not None:_bad()
        if stamp is not None or match is not None:_bad()
    derived=_identity_state(state,match,total,basis)
    if p["identity_state"]!=derived:_bad()
    return {"state":state,"feed_timestamp":stamp,"version_match":match,"qualifying_observations":total,
            "matched_route_observations":selected,"other_indexed_route_observations":other,
            "route_identity_counts":basis,"identity_state":derived}


def _validated_record(value):
    r=_mapping(value,_RECORD_KEYS)
    if set(r)!=_RECORD_KEYS or type(r["schema"]) is not int or r["schema"]!=1:_bad()
    completed=_epoch(r["completed_at"]);checked=_epoch(r["checked_at"])
    if not 0<=completed-checked<=BUS_MAX_AGE:_bad()
    digest=r["index_version_sha256"]
    if not isinstance(digest,str) or not _DIGEST.fullmatch(digest):_bad()
    for field,keys in (("provider",_PROVIDER_KEYS),("positions",_FEED_KEYS),("trip_updates",_FEED_KEYS),("hyderabad",_AREA_KEYS)):
        if not isinstance(r[field],dict) or set(r[field])!=keys:_bad()
    provider=_provider(r["provider"])
    positions=_feed(r["positions"],provider);updates=_feed(r["trip_updates"],provider)
    health=_enum(r["source_status"],_HEALTH)
    if _health_state(provider,positions,updates)!=health:_bad()
    area=_area(r["hyderabad"],positions,checked)
    return {"schema":1,"completed_at":completed,"checked_at":checked,"index_version_sha256":digest,
            "source_status":health,"provider":provider,"positions":positions,"trip_updates":updates,"hyderabad":area}


def project_snapshot(snapshot, *, expected_version: str, completed_at: int|None=None) -> dict:
    """Project one trusted map result; raw records and arbitrary strings never leave.

    The local expected archive version is represented by a SHA-256 scope tag,
    not by a provider-supplied version string. Completion can be a little later
    than the map check; timestamps describe the completed diagnostic, not now.
    """
    if not isinstance(expected_version,str) or not _VERSION.fullmatch(expected_version):_bad()
    s=_mapping(snapshot,{"status","checked_at","feed_timestamp","age_seconds","feed_version","static_version_match",
                         "observed_count","matched_route_count","other_indexed_route_count","unknown_route_count","source_health"})
    checked=_epoch(s["checked_at"])
    completed=checked if completed_at is None else _epoch(completed_at)
    d=_mapping(s["source_health"],{"status","checked_at","provider","positions","trip_updates"})
    if _epoch(d["checked_at"])!=checked:_bad()
    provider=_provider(d["provider"])
    positions=_feed(d["positions"],provider);updates=_feed(d["trip_updates"],provider)
    state=_enum(s["status"],_MAP_STATES)
    total=_count(s["observed_count"],optional=True)
    basis=s.get("route_identity_counts")
    if state=="fresh_observations":
        match=_flag(s["static_version_match"])
        basis=_count_dict(basis,_IDENTITY)
        if _count(s["unknown_route_count"])!=basis["unknown"]:_bad()
        if match is True and s["feed_version"]!=expected_version:_bad()
        stamp=_epoch(s["feed_timestamp"])
        if _age(s["age_seconds"])!=checked-stamp:_bad()
    else:
        if basis is not None or s["unknown_route_count"] is not None:_bad()
        # The legacy mapper may parse numeric-looking header strings before
        # the strict source-health gate rejects them. Do not retain that stamp
        # or any apparent version association for a rejected map. The strict
        # provider/position diagnostic remains available independently.
        stamp=match=None
    area={"state":state,"feed_timestamp":stamp,"version_match":match,"qualifying_observations":total,
          "matched_route_observations":_count(s["matched_route_count"],optional=True),
          "other_indexed_route_observations":_count(s["other_indexed_route_count"],optional=True),
          "route_identity_counts":basis,"identity_state":_identity_state(state,match,total,basis)}
    return _validated_record({"schema":1,"completed_at":completed,"checked_at":checked,
                              "index_version_sha256":sha256(expected_version.encode("ascii")).hexdigest(),
                              "source_status":_enum(d["status"],_HEALTH),"provider":provider,
                              "positions":positions,"trip_updates":updates,"hyderabad":area})


def _comparison(before,after,*,before_generation,after_generation):
    a,b=before["hyderabad"],after["hyderabad"]
    result={"from_completed_at":before["completed_at"],"to_completed_at":after["completed_at"],
            "status":"not_comparable","source_state_changed":None,"identity_state_changed":None,"delta":None}
    if before["index_version_sha256"]!=after["index_version_sha256"]:
        return result|{"status":"index_version_changed"}
    state_keys=lambda x:(x["source_status"],x["provider"]["state"],x["positions"]["state"],x["trip_updates"]["state"],x["hyderabad"]["state"])
    result["source_state_changed"]=state_keys(before)!=state_keys(after)
    # Source health can change between completed checks. Identity-category
    # changes are only compared across two admitted generation timestamps.
    if before["positions"]["state"]!="accepted" or after["positions"]["state"]!="accepted":
        return result|{"status":"position_source_not_accepted"}
    if a["state"]!="fresh_observations" or b["state"]!="fresh_observations" or a["version_match"] is not True or b["version_match"] is not True:
        return result|{"status":"identity_accounting_unavailable"}
    if after_generation=="repeated_feed_generation":
        return result|{"status":"repeated_feed_generation"}
    if after_generation=="nonmonotonic_feed_generation":
        return result|{"status":"nonmonotonic_feed_generation"}
    if before_generation!="forward":
        return result|{"status":"previous_generation_not_comparable"}
    if b["feed_timestamp"]<=a["feed_timestamp"]:_bad()  # invariant of admitted generations
    # Only compatible successive source generations may report account deltas.
    # No indication that any particular vehicle was gained/lost.
    old=before["positions"]["entity_counts"];new=after["positions"]["entity_counts"]
    delta={"statewide_position_rows":{k:new[k]-old[k] for k in _ACCOUNT},
           "hyderabad_qualifying_observations":b["qualifying_observations"]-a["qualifying_observations"],
           "hyderabad_route_identity_counts":{k:b["route_identity_counts"][k]-a["route_identity_counts"][k] for k in _IDENTITY}}
    return result|{"status":"comparable","identity_state_changed":a["identity_state"]!=b["identity_state"],"delta":delta}


def summarize(records: list[dict]) -> dict:
    """Verify a bounded series and compare adjacent completed observations.

    Duplicate or nonmonotonic *completion* times invalidate the series instead
    of silently sorting/drop-deduplicating records. Duplicate/older provider
    timestamps and cross-version records produce noncomparable boundaries,
    not deltas. No cumulative vehicle counts or cross-snapshot identity joins.
    """
    if not isinstance(records,list) or not 1<=len(records)<=MAX_RECORDS:_bad()
    safe=[_validated_record(r) for r in records]
    completed=[r["completed_at"] for r in safe]
    checked=[r["checked_at"] for r in safe]
    if any(b<=a for a,b in zip(completed,completed[1:])) or any(b<=a for a,b in zip(checked,checked[1:])):_bad()
    # Reject replay/rollback generations against a per-index high-water
    # timestamp, not just the immediately preceding record. Two consecutive
    # older generations must never become a new comparison baseline.
    high={};generation=[]
    for row in safe:
        area=row["hyderabad"];digest=row["index_version_sha256"]
        if row["positions"]["state"]!="accepted" or area["state"]!="fresh_observations" or area["version_match"] is not True:
            generation.append("unavailable");continue
        stamp=area["feed_timestamp"];prior=high.get(digest)
        if prior is None or stamp>prior:
            generation.append("forward");high[digest]=stamp
        else:generation.append("repeated_feed_generation" if stamp==prior else "nonmonotonic_feed_generation")
    changes=[_comparison(a,b,before_generation=generation[i],after_generation=generation[i+1])
             for i,(a,b) in enumerate(zip(safe,safe[1:]))]
    def count_states(values):
        values=list(values)
        return {k:values.count(k) for k in sorted(set(values))}
    return {"schema":1,"samples":len(safe),"records":safe,"adjacent_comparisons":changes,
            "summary":{"source_health_states":count_states(r["source_status"] for r in safe),
                       "position_source_states":count_states(r["positions"]["state"] for r in safe),
                       "hyderabad_identity_states":count_states(r["hyderabad"]["identity_state"] for r in safe),
                       "comparison_states":count_states(c["status"] for c in changes)},
            "scope_note":_SCOPE,"statewide_note":_STATEWIDE,"comparison_note":_COMPARE}
