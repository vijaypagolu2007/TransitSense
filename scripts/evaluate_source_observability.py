"""Deterministic aggregate source series evaluation; no real requests.

All cases use synthetic provider payloads and an in-memory static fixture
through genuine health/map adapters. No raw rows or identities in report.
"""
from collections import Counter
from contextlib import closing
from copy import deepcopy
import json, sqlite3
from unittest.mock import patch

from transitsense import map_snapshot, source_health, source_observability as policy
from transitsense.gtfs import SCHEMA

NOW=1_798_200_000
VERSION="PRIVATE-obs-fixture"
ROUTE="PRIVATE-route-fixture"
TRIP="PRIVATE-trip-fixture"

# Independent predeclared outcome expectations.
SCENARIOS=(
    ("mixed_to_sparse",("comparable",),"all_route_unknown",None),
    ("zero_qualifying",("comparable",),"no_qualifying_observations",None),
    ("stale_provider",("position_source_not_accepted",),"observations_unavailable",None),
    ("version_mismatch",("position_source_not_accepted",),"identity_source_incompatible",None),
    ("updates_unavailable",("comparable",),"mixed_identity_coverage",None),
    ("repeated_generation",("repeated_feed_generation",),"mixed_identity_coverage",None),
    ("rollback_chain",("nonmonotonic_feed_generation","nonmonotonic_feed_generation","previous_generation_not_comparable","comparable"),"mixed_identity_coverage",None),
    ("different_index_version",("index_version_changed",),"mixed_identity_coverage",None),
    ("malformed_numeric_header",("position_source_not_accepted",),"observations_unavailable",None),
    ("duplicate_completion",(),None,"rejected"),
    ("nonmonotonic_completion",(),None,"rejected"),
    ("forged_identity_counts",(),None,"rejected"),
    ("forged_statewide_counts",(),None,"rejected"),
    ("forged_accepted_stamp",(),None,"rejected"),
    ("too_many_records",(),None,"rejected"),
)


def fixture_conn(version):
    c=sqlite3.connect(":memory:")
    c.executescript(SCHEMA)
    c.executemany("INSERT INTO metadata VALUES (?,?)",[("mode","bus"),("feed_version",version)])
    c.execute("INSERT INTO routes VALUES (?,?,?)",(ROUTE,"PRIVATE-label","PRIVATE-name"))
    c.execute("INSERT INTO trips VALUES (?,?,?,?,?)",(TRIP,ROUTE,"svc","",0))
    return c


def sample(offset=0,*,rows="mixed",generation=None,provider="healthy",index_version=VERSION,feed_version=VERSION,updates="valid"):
    now=NOW+offset;stamp=now-5 if generation is None else generation
    status={"ok":True,"feed_time":stamp,"static_feed_version":feed_version,"error":"PRIVATE-opaque"}
    if provider=="stale":status["feed_time"]=now-120
    def position(i,selector,at=now-5,lat=17.41999999):
        return {"id":"PRIVATE-entity-"+str(i),"vehicle":{"vehicle":{"id":"PRIVATE-vehicle-"+str(i)},
            "timestamp":at,"position":{"latitude":lat,"longitude":78.51999999},
            "trip":{"routeId":ROUTE if selector=="reported" else None,"tripId":TRIP if selector in ("reported","trip") else None}}}
    positions=[position(i,k) for i,k in enumerate({"mixed":("reported","trip","unknown"),"sparse":("unknown",),"zero":()}[rows])]
    # Publisher-wide freshness accounting contains one out-of-area row and
    # one stale row; area observation accounting must not include either.
    positions += [position(10,"reported",lat=10),position(11,"reported",at=now-91)]
    p={"header":{"timestamp":f"{stamp}e0" if provider=="malformed" else stamp,"feedVersion":feed_version},"entity":positions}
    u=None if updates=="missing" else {"header":{"timestamp":stamp,"feedVersion":feed_version},"entity":[
        {"id":"PRIVATE-update","tripUpdate":{"timestamp":now-5,"trip":{"tripId":TRIP}}}]}
    cache={map_snapshot.BUS_STATUS:status,map_snapshot.POSITIONS:p}
    with closing(fixture_conn(index_version)) as c:
        m=map_snapshot.snapshot(lambda url:deepcopy(cache[url]),now,c,[],clock=lambda:now)
    m["source_health"]=source_health.diagnose(status,p,u,now=now,expected_version=index_version)
    safe=policy.project_snapshot(m,expected_version=index_version)
    if provider in ("stale","malformed"):
        assert safe["hyderabad"]["feed_timestamp"] is None and safe["hyderabad"]["qualifying_observations"] is None
    return safe


def input_records(name):
    a=sample()
    if name=="mixed_to_sparse":return [a,sample(40,rows="sparse")]
    if name=="zero_qualifying":return [a,sample(40,rows="zero")]
    if name=="stale_provider":return [a,sample(40,provider="stale")]
    if name=="version_mismatch":return [a,sample(40,feed_version="PRIVATE-incompatible")]
    if name=="updates_unavailable":return [a,sample(40,updates="missing")]
    if name=="repeated_generation":return [a,sample(30,generation=NOW-5)]
    if name=="rollback_chain":return [a,sample(10,generation=NOW-10),sample(20,generation=NOW-7),sample(30),sample(60)]
    if name=="different_index_version":return [a,sample(40,index_version="PRIVATE-other",feed_version="PRIVATE-other")]
    if name=="malformed_numeric_header":return [a,sample(40,provider="malformed")]
    if name=="duplicate_completion":return [a,deepcopy(a)]
    if name=="nonmonotonic_completion":return [sample(30),a]
    if name=="forged_identity_counts":
        a["hyderabad"]["route_identity_counts"]["unknown"]+=1;return [a]
    if name=="forged_statewide_counts":
        a["positions"]["entity_counts"]["fresh"]+=1;return [a]
    if name=="forged_accepted_stamp":
        a["hyderabad"]["feed_timestamp"]-=1;return [a]
    if name=="too_many_records":return [sample(n*10) for n in range(13)]
    raise AssertionError("Unknown fixture")


def run():
    outcomes=[];external=[]
    def deny(*args,**kwargs):external.append(True);raise AssertionError("No external request")
    with patch("socket.socket.connect",side_effect=deny),patch("transitsense.live.get_json",side_effect=deny):
        for name,expected,identity,negative in SCENARIOS:
            rows=input_records(name);before=deepcopy(rows)
            try:r=policy.summarize(rows)
            except ValueError:
                assert negative=="rejected",(name,"unexpected reject")
                outcomes.append({"scenario":name,"outcome":"rejected"})
                continue
            assert negative is None and before==rows
            statuses=tuple(c["status"] for c in r["adjacent_comparisons"])
            assert statuses==expected and r["records"][-1]["hyderabad"]["identity_state"]==identity,(name,statuses)
            for c in r["adjacent_comparisons"]:assert (c["delta"] is not None)==(c["status"]=="comparable")
            rendered=json.dumps(r)
            assert "PRIVATE-" not in rendered and "17.41999999" not in rendered and "78.51999999" not in rendered
            if name=="mixed_to_sparse":
                delta=r["adjacent_comparisons"][0]["delta"]
                assert delta["hyderabad_qualifying_observations"]==-2
                assert delta["hyderabad_route_identity_counts"]=={"reported_route":-1,"indexed_trip_route":-1,"unknown":0}
                assert r["records"][-1]["positions"]["entity_counts"]["fresh"]==2
            if name=="zero_qualifying":
                assert r["records"][-1]["positions"]["entity_counts"]["fresh"]==1
                assert r["records"][-1]["hyderabad"]["qualifying_observations"]==0
            if name=="updates_unavailable":
                assert r["records"][-1]["source_status"]=="degraded" and r["records"][-1]["trip_updates"]["state"]=="unavailable"
            outcomes.append({"scenario":name,"outcome":"verified","samples":r["samples"],
                             "comparison_statuses":list(statuses),"final_identity_state":identity,
                             "last_position_source_state":r["records"][-1]["positions"]["state"]})
    assert not external
    comparisons=Counter(s for x in outcomes for s in x.get("comparison_statuses",[]))
    return {"label":"Controlled synthetic source-observation series, not service or unique fleet coverage",
            "metrics":{"controlled_cases":len(outcomes),"mismatches":0,"rejected_malformed_or_nonmonotonic_series":sum(x["outcome"]=="rejected" for x in outcomes),
                       "comparison_states":dict(sorted(comparisons.items())),"external_provider_requests":0,"model_calls":0,"memory_writes":0},
            "cases":outcomes}


if __name__=="__main__":print(json.dumps(run(),sort_keys=True,indent=2))
