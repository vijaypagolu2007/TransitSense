"""Offline fault controls and a clean dispatch after each. Exclude from latency data."""
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import validate_commutes as validation
    from .routing_reference import require, sources
else:
    import validate_commutes as validation
    from routing_reference import require, sources


def run(service_type, ref, cases, tmp):
    bus, walk, shape = sources()
    query = dict(cases["C01"], allow_transfer=False)
    pin = dict(cases["C08"], allow_transfer=False)
    clock = datetime.fromisoformat(query["depart_at"])
    memory = tmp / "unused.sqlite3"
    absent, damaged = tmp / "absent", tmp / "damaged"
    damaged.mkdir()
    for source in (bus, walk, shape):
        (damaged / source.name).write_bytes(b"invalid index")
    calls = []

    def deny(*args, **kwargs):
        calls.append(True)
        raise RuntimeError("External services disabled")

    def service(index=bus.parent, ped=walk.parent, shapes=shape.parent):
        return service_type(index, memory, walk_dir=ped, shape_dir=shapes,
                            clock=lambda: clock, model_factory=deny, live_factory=deny)

    clean = service()
    good = clean.dispatch("recommend", query)
    require(good["status"] == "ok" and good["journeys"], "No initial control journey")
    best = validation.check.itinerary(ref, query, good["journeys"][0])
    outcomes = []

    def check(name, svc, payload, accept, action="recommend"):
        response = svc.dispatch(action, payload)
        for journey in response.get("journeys", []):
            validation.check.itinerary(ref, payload, journey)
        retry = clean.dispatch("recommend", query)
        valid = (retry["status"] == "ok" and retry["recommended_index"] == 0
                 and validation.check.itinerary(ref, query, retry["journeys"][0]) == best)
        outcomes.append(dict(control=name, expected=bool(accept(response)), retry=valid))
        require(not calls and not memory.exists(), "Unexpected side effect")
        print(name, "expected", outcomes[-1]["expected"], "retry", valid, flush=True)

    require(max(row["end_date"] for row in ref.services.values()) < "20360528"
            and not any(day >= "20360528" and code == 1 for (_, day), code in ref.exceptions.items()),
            "Future control is inside the schedule")
    check("outside_calendar", clean, dict(query, depart_at="2036-06-05" + query["depart_at"][10:]),
          lambda r: not r.get("journeys") and r["coverage"]["inactive_calendar"]
          and "calendar" in r["reason"] and r["decision"]["next_step"])
    check("missing_metro", clean, dict(query, transport="metro"),
          lambda r: r["status"] == "unavailable" and "filter" in r["error"])
    stale = dict(query["origin"], lat=query["origin"]["lat"] + .00001)
    check("changed_coordinates", clean, dict(query, origin=stale),
          lambda r: r["status"] == "invalid_request" and "Search again" in r["error"])

    def nearby(point):
        return dict(lat=point["lat"], lon=point["lon"], mode="bus", include_walk=True, limit=10)

    check("no_nearby", clean, nearby(cases["C18"]["origin"]),
          lambda r: r["walking_status"] == "no_stops" and not r["candidates"], "nearby")
    for directory in (absent, damaged):
        check(directory.name + "_bus", service(index=directory), query,
              lambda r: r["status"] == "unavailable" and "index" in r["error"])
        check(directory.name + "_exact", service(ped=directory), query,
              lambda r: r["status"] == "ok" and r["journeys"] and
              all(not w["path"] for j in r["journeys"] for w in j["walks"]))
        check(directory.name + "_pin", service(ped=directory), pin,
              lambda r: not r.get("journeys") and "walking index" in r["reason"] and r["decision"]["next_step"])
        check(directory.name + "_nearby", service(ped=directory), nearby(query["origin"]),
              lambda r: r["candidates"] and r["walking_status"] == "unavailable"
              and all("walk" not in s for s in r["candidates"]), "nearby")
        check(directory.name + "_shapes", service(shapes=directory), query,
              lambda r: r["status"] == "ok" and r["journeys"] and
              all(not (leg.get("geometry") or {}).get("path") for j in r["journeys"] for leg in j["legs"]))
    return outcomes


def main():
    sys.addaudithook(validation.check.block_network)
    _, sample = validation.locked()
    sys.path.insert(0, str(Path.cwd()))
    import transitsense
    from transitsense.console import ConsoleService
    from transitsense.multimodal import INTERCHANGE_FILE
    require(Path(transitsense.__file__).resolve().parents[1] == Path.cwd().resolve()
            and not Path(INTERCHANGE_FILE).exists(), "Check application root and interchange configuration")
    cases = {c["id"]: c["payload"] for c in sample["cases"]}
    with ExitStack() as stack, TemporaryDirectory() as tmp:
        ref = validation.CommuteReference(stack, validation.check.MAP)
        require(ref.fingerprints == sample["inputs"], "Reference inputs changed")
        results = run(ConsoleService, ref, cases, Path(tmp))
    require(validation.fingerprints() == sample["inputs"], "Changed input")
    print(json.dumps(dict(version=transitsense.__version__, total=len(results),
                          expected=sum(r["expected"] for r in results), retries=sum(r["retry"] for r in results))))
    require(len(results) == 14 and all(r["expected"] and r["retry"] for r in results), "Recovery check failed")


if __name__ == "__main__":
    main()
