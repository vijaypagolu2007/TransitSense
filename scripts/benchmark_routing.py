"""Compare two local source roots on one frozen bus and pedestrian sample.

Run this script by absolute path from each source root. Cases, coordinates,
diagnostics and itineraries are private. Only the aggregate is printed. See
RELEASE.md for the protocol, independent checks and source requirements.
"""
import argparse
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import statistics
import struct
import sys
import time

if __package__:
    from .routing_reference import Reference, digest, metres, pos, require, sources, stamp, IST
else:
    from routing_reference import Reference, digest, metres, pos, require, sources, stamp, IST

HOME = Path(__file__).resolve().parents[1] / ".review" / "routing-103"
MAP = Path("transitsense/web/basemap/hyderabad.geojson")
instant = datetime.fromisoformat
PROTOCOL = """Seed 103. Four dates per stratum. Hold out the fourth date in each.
Require a verified itinerary per feasible request and zero unverifiable options.
Check order, times, gaps, edges, shape, transfers, rank and arrival deadline.
A witness is an elapsed-time ceiling. Report slower supported options separately.
Count incomplete searches and report time limits. Time sequential local dispatch,
including place or nearby lookup where applicable, excluding setup and scoring.
Use the same interpreter, sources and measurement rules for both revisions.
Do not infer real-world arrival accuracy or unrestricted network coverage.
"""


def freeze():
    HOME.mkdir(parents=True, exist_ok=False)
    with ExitStack() as stack:
        reference = Reference(stack, MAP)
        sample = reference.freeze()
    require(sample["inputs"] == [digest(p) for p in [*sources(), MAP]], "Inputs changed during selection")
    path = HOME / "manifest.json"
    with path.open("x", encoding="utf-8", newline="\r\n") as out:
        json.dump(sample, out, sort_keys=True, ensure_ascii=True, indent=2)
    protocol = HOME / "PROTOCOL.md"
    protocol.write_text(PROTOCOL, encoding="utf-8")
    (HOME / "freeze.json").write_text(json.dumps({
        "manifest": digest(path), "protocol": digest(protocol),
    }, indent=2), encoding="utf-8")
    print("Frozen", len(sample["cases"]), "cases")


def block_network(name, args):
    if name in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        raise RuntimeError("External access disabled in the routing benchmark")


def collect(service, case):
    payload = case["payload"]
    lookup = None
    board = None
    started = time.perf_counter_ns()
    if "lookup" in case:
        lookup = service.dispatch("point-catalog", case["lookup"])
    if "nearby" in case:
        lookup = service.dispatch("nearby", case["nearby"])
        if any(x.get("stop_id") == payload["origin"]["stop_id"] for x in lookup.get("candidates", [])):
            board = service.dispatch("stop-board", {"stop_id": payload["origin"]["stop_id"]})
    result = service.dispatch("recommend", payload)
    elapsed_ms = (time.perf_counter_ns()-started)/1e6
    return dict(id=case["id"], elapsed_ms=elapsed_ms, result=result, lookup=lookup, board=board)


def run(home, label, split):
    sys.path.insert(0, str(Path.cwd()))
    from transitsense.console import ConsoleService
    import transitsense
    require(Path(transitsense.__file__).resolve().parent.parent == Path.cwd().resolve(), "Wrong source root")
    from transitsense import __version__
    require(__version__ == {"baseline": "1.0.2", "candidate": "1.0.3"}[label], "Wrong source version")
    base = home/"manifest.json"
    freeze = json.loads((home/"freeze.json").read_text())
    require(digest(base) == freeze["manifest"] and digest(home/"PROTOCOL.md") == freeze["protocol"],
            "Manifest or protocol changed")
    frozen = json.loads(base.read_text(encoding="utf-8"))
    paths = sources()
    require(frozen["inputs"] == [digest(p) for p in [*paths, MAP]], "Changed inputs")
    require(not Path(".transitsense/interchanges.json").exists(), "Isolate private configuration")
    expected = [x for x in frozen["cases"] if x["split"] == split]
    require(len(expected) == (36 if split == "dev" else 12), "Unexpected split size")
    memory = home/(label+"-unused.sqlite3")
    require(not memory.exists(), "Unexpected memory file")
    now = [None]
    def deny(*args, **kwargs):
        raise RuntimeError("Providers disabled")
    svc = ConsoleService(paths[0].parent, memory, clock=lambda: now[0], live_factory=deny,
                         model_factory=deny, walk_dir=paths[1].parent, shape_dir=paths[2].parent)
    with (home/(label+"-"+split+".jsonl")).open("x", encoding="utf-8") as f:
        for i, case in enumerate(expected, 1):
            now[0] = datetime.fromisoformat(case["payload"]["depart_at"]).astimezone(IST)
            row = collect(svc, case)
            row.update(version=__version__, manifest=freeze["manifest"], python=sys.version.split()[0])
            print(json.dumps(row, ensure_ascii=True, allow_nan=False, separators=(",",":")), file=f, flush=True)
            print(label, split, i, "of", len(expected), flush=True)
    require(not memory.exists(), "Unexpected memory writes")
    require(frozen["inputs"] == [digest(p) for p in [*sources(), MAP]], "Changed inputs")


def segment_index(shape, p):
    """Ordered projection on actual adjacent vertices (including clipped endpoints)."""
    for i, (a, b) in enumerate(zip(shape, shape[1:])):
        d = [y-x for x,y in zip(a,b)]
        norm = sum(x*x for x in d)
        if norm:
            t = sum((p[k]-a[k])*d[k] for k in (0,1))/norm
            if -1e-8 <= t <= 1+1e-8 and max(abs(p[k]-a[k]-t*d[k]) for k in (0,1)) < 1e-9:
                yield i + min(1, max(0, t))


def check_shape(ref, leg, start, end):
    geo = leg.get("geometry")
    if geo is None:
        return
    sequence = [dict(p) for p in ref.bus.execute(
        "SELECT st.sequence,st.stop_id,s.name,s.lat,s.lon FROM stop_times st JOIN stops s USING(stop_id) "
        "WHERE st.trip_id=? AND st.sequence BETWEEN ? AND ? ORDER BY st.sequence",
        (leg["trip_id"], leg["from_sequence"], leg["to_sequence"]))]
    require(geo["points"] == sequence, "ordered stop geometry")
    if geo["type"] != "gtfs_shape":
        require(geo["type"] == "stop_sequence_schematic" and not geo.get("path"), "invented bus polyline")
        return
    sid, data = ref.shape.execute("SELECT s.shape_id,vertices FROM trip_shapes t "
                                 "JOIN shapes s USING(shape_id) WHERE trip_id=?", (leg["trip_id"],)).fetchone()
    require(geo["evidence"]["shape_id"] == sid and
            geo["evidence"]["sha256"] == ref.meta[0]["sha256"], "shape identity")
    shape = list(struct.iter_unpack("<dd", data))
    line = geo["path"]
    require(len(line) >= 2 and metres(line[0],start) <= 101 and metres(line[-1],end) <= 101,
            "shape stop alignment")
    require(abs(sum(metres(a,b) for a,b in zip(line,line[1:]))-geo["distance_m"])
            <= max(2, geo["distance_m"]*.003), "shape distance")
    inner = [pos(x) for x in line[1:-1]]
    for a in segment_index(shape,pos(line[0])):
        for b in segment_index(shape,pos(line[-1])):
            if b <= a:
                continue
            inside = []
            for coord in shape[math.floor(a)+1:math.ceil(b)]:
                if coord not in (pos(line[0]),pos(line[-1])) and (not inside or inside[-1]!=coord):
                    inside.append(coord)
            if inside == inner:
                return
    raise ValueError("shape order or clipped vertices")


def leg_times(ref, leg):
    tid, day = leg["trip_id"], leg["service_date"]
    require(leg["mode"] == "bus" and leg["route_id"] == ref.trips[tid][0] and ref.active(tid,day),
            "trip or service day")
    direction = ref.trips[tid][2]
    require(type(leg["direction_id"]) is type(direction) and leg["direction_id"] == direction,
            "trip direction")
    seq = {r["sequence"]:r for r in ref.times(tid)}
    a, b = seq[leg["from_sequence"]], seq[leg["to_sequence"]]
    require(a["sequence"] < b["sequence"] and a["stop_id"] == leg["from_stop_id"] and
            b["stop_id"] == leg["to_stop_id"] and a["pickup_type"] in (0,None)
            and b["drop_off_type"] in (0,None), "stop order or permission")
    departure, arrival = instant(stamp(day,a["departure"])), instant(stamp(day,b["arrival"]))
    require(instant(leg["departure"]) == departure <= arrival == instant(leg["arrival"]), "timetable")
    basis = "schedule_approximate" if 0 in (a["timepoint"], b["timepoint"]) else "schedule"
    require(leg["timing_basis"] == basis, "timetable precision")
    check_shape(ref, leg, ref.stops[a["stop_id"]], ref.stops[b["stop_id"]])
    return departure,arrival


def matches_point(actual, expected, *, user_endpoint=False):
    # A user-side pin on the legacy second pass omits the already checked
    # selection ID. A boarding/exit stop must always carry its actual ID.
    return (pos(actual) == pos(expected) and "metro_stop_id" not in actual
            and ((user_endpoint and "stop_id" not in actual)
                 or actual.get("stop_id") == expected.get("stop_id")))


def walk_time(ref, walk, start, end, when, kind):
    require(matches_point(walk["from"], start, user_endpoint=kind == "access")
            and matches_point(walk["to"], end, user_endpoint=kind == "egress"), "walk endpoint identity")
    require(walk["kind"] == kind and instant(walk["departure"]) == when, "walk departure")
    elapsed = walk["elapsed_seconds"]
    finish = when+timedelta(seconds=elapsed)
    require(instant(walk["arrival"]) == finish, "walk clock")
    if walk["type"] == "exact_indexed_stop":
        require(kind in ("access","egress") and not walk["path"] and not walk["distance_m"] and not elapsed and
                pos(start)==pos(end) and {v.get("stop_id") for v in (start,end) if "stop_id" in v}
                == {walk["evidence"]["stop_id"]}, "exact stop changed")
        return finish
    require(walk["type"]=="osm_pedestrian_path" and walk["evidence"]["sha256"] == ref.meta[1]["sha256"],
            "pedestrian source")
    first, last = ref.snap(start), ref.snap(end)
    path = walk["path"]
    require(first and last and first[1]!=last[1] and len(path)>=2 and
            pos(path[0])==pos(first[2]) and pos(path[-1])==pos(last[2]), "canonical snap")
    require(round(first[0])==walk["origin_snap_m"] and round(last[0])==walk["destination_snap_m"], "snap distance")
    costs = {first[1]:0.}
    for x,y in zip(path,path[1:]):
        nxt = {}
        for prev, cost in costs.items():
            for node, length, lat, lon in ref.neighbors(prev):
                if (lat,lon)==pos(y) and length>0 and abs(metres(x,y)-length)<=.02:
                    nxt[node] = min(nxt.get(node,math.inf),cost+length)
        costs = nxt
    require(last[1] in costs,"directed edges")
    dist = costs[last[1]]
    limit = {"access":1800,"egress":1800,"transfer":600,"direct":5000}[kind]
    total = dist+first[0]+last[0]
    require(total <= limit+1e-6 and round(dist)==walk["distance_m"]==walk["mapped_distance_m"], "walk length")
    # Legacy conservative allowances can use rounded metres plus a one-metre error bound.
    minimum = math.ceil(total/1.2-1e-7)
    allowed = math.ceil(round(dist)/1.2)+math.ceil((round(first[0])+round(last[0])+1)/1.2)
    require(minimum<=elapsed<=max(allowed,minimum) and
            elapsed==walk["mapped_walk_seconds"]+walk["assumed_gap_seconds"], "walk duration")
    if "graph_elapsed_seconds" in walk:
        require(walk["graph_elapsed_seconds"] == minimum, "unrounded graph duration")
    return finish


def check_change(ref, legs, walks, transfer, arrival, departure):
    """Recompute the whole connection for a feed without explicit transfer rules."""
    a, b = legs[0]["to_stop_id"], legs[1]["from_stop_id"]
    require(transfer["from_stop_id"] == a and transfer["to_stop_id"] == b
            and transfer["from_mode"] == transfer["to_mode"] == "bus"
            and transfer["station_access_allowance_seconds"] == 0
            and transfer["buffer_seconds"] == 300
            and legs[0]["trip_id"] != legs[1]["trip_id"], "change identity and buffer")
    interval = int((departure-arrival).total_seconds())
    if a == b:
        require(transfer["kind"] == "same_stop_wait" and len(walks) == 2
                and transfer["basis"] == "same_stop_assumed_buffer"
                and transfer["min_transfer_seconds"] == 300
                and transfer["actual_minimum_wait_seconds"] == interval >= 300
                and instant(transfer["departure"]) == arrival
                and instant(transfer["arrival"]) == departure, "same-stop connection")
        return
    require(transfer["kind"] == "walking_stop_change" and len(walks) == 3, "change geometry")
    walk = walks[1]
    ready = walk_time(ref, walk, ref.stops[a], ref.stops[b], arrival, "transfer")
    duration = int((ready-arrival).total_seconds())
    require(transfer["basis"] == "walk_assumed_buffer" and transfer["explicit_min_seconds"] == 0
            and transfer["mapped_walk_seconds"] == walk["mapped_walk_seconds"]
            and transfer["assumed_gap_seconds"] == walk["assumed_gap_seconds"]
            and transfer["actual_connection_seconds"] == interval
            and transfer["actual_wait_seconds"] == interval-duration >= 300
            and transfer["min_total_seconds"] == duration+300, "walking connection")


def itinerary(ref, request, j):
    origin, destination = request["origin"], request["destination"]
    start = instant(request["depart_at"])
    legs, walks = j["legs"], j["walks"]
    require(instant(j["depart_at"]) == start and j["live_status"] == "not_evaluated",
            "request or live status")
    require(len(legs)<=1+int(request["allow_transfer"]) and j["transfers"]==max(0,len(legs)-1), "leg count")
    if not legs:
        require(j["mode"] == "walk" and len(walks) == 1 and not j.get("transfer"), "direct walk")
        end = walk_time(ref,walks[0],origin,destination,start,"direct")
    else:
        require(j["mode"] == "bus" and j["evidence"]["bus"]["sha256"] == ref.meta[0]["sha256"],
                "mode or timetable source")
        ready = walk_time(ref, walks[0], origin, ref.stops[legs[0]["from_stop_id"]], start, "access")
        depart, arrive = leg_times(ref, legs[0])
        require(depart >= ready, "missed boarding")
        if len(legs) == 2:
            onward, finish = leg_times(ref, legs[1])
            check_change(ref, legs, walks, j["transfer"], arrive, onward)
            arrive = finish
        else:
            require(len(walks) == 2 and not j.get("transfer"), "unexpected change")
        end=walk_time(ref,walks[-1],ref.stops[legs[-1]["to_stop_id"]],destination,arrive,"egress")
    deadline = request.get("arrive_by")
    status = ("not_requested" if not deadline else "schedule_suggests_within_deadline"
              if end <= instant(deadline) else "schedule_suggests_after_deadline")
    require(j["deadline"]["arrive_by"] == deadline and
            j["deadline"]["status"] == j["scheduled_deadline_status"] == status, "deadline")
    require(instant(j["arrival"])==end and len(j["arrival_window"]) == 2 and
            all(instant(x)==end for x in j["arrival_window"]) and
            (end-start).total_seconds()==j["total_elapsed_seconds"]<=86400 and
            j["total_walk_distance_m"]==sum(w["distance_m"] for w in walks), "elapsed time")
    return end


def time_limit(coverage):
    """Inspect reported reasons, including older planners' nested lists."""
    for name in ("truncation_reason", "truncation_reasons"):
        reasons = coverage.get(name) or ()
        if isinstance(reasons, str):
            reasons = (reasons,)
        if any("time_budget" in reason or "timeout" in reason for reason in reasons):
            return True
    return any(time_limit(item) for item in coverage.values() if isinstance(item, dict))


def board_ok(ref, selected, name, at, board):
    """Bind public board rows to boardable occurrences at the chosen stop."""
    start = instant(at)
    end = start + timedelta(hours=1)
    rows = board.get("departures", [])
    if not (board.get("status") == "ok" and board["stop_name"] == name
            and board["timing_scope"] == "published_schedule_only"
            and board["live_status"] == "not_evaluated"
            and instant(board["depart_at"]) == start and instant(board["window_end"]) == end
            and 1 <= len(rows) <= 12):
        return False
    # The public board deliberately omits trip IDs. Compare the multiset of
    # dated departures with a downstream alighting opportunity instead.
    possible = Counter()
    occurrences = ref.bus.execute(
        "SELECT a.trip_id,a.departure,a.timepoint,r.short_name,r.long_name "
        "FROM stop_times a JOIN trips t ON t.trip_id=a.trip_id JOIN routes r ON r.route_id=t.route_id "
        "WHERE a.stop_id=? AND coalesce(a.pickup_type,0)=0 AND a.departure>=0 AND EXISTS "
        "(SELECT 1 FROM stop_times b WHERE b.trip_id=a.trip_id AND b.sequence>a.sequence "
        "AND coalesce(b.drop_off_type,0)=0 AND b.arrival>=a.departure)", (selected,))
    for trip, seconds, timepoint, number, route in occurrences:
        for calendar_day in {start.date(), end.date()}:
            service_day = (calendar_day-timedelta(days=seconds//86400)).isoformat()
            when = instant(stamp(service_day, seconds))
            if start <= when <= end and ref.active(trip, service_day):
                basis = "schedule_approximate" if timepoint == 0 else "schedule"
                possible[when, number or None, route or None, basis] += 1
    previous = start
    for row in rows:
        when = instant(row["departure"])
        key = when, row["route_number"], row["route_name"], row["timing_basis"]
        if when < previous or possible[key] < 1:
            return False
        possible[key] -= 1
        previous = when
    return True


def lookup_ok(ref, case, row):
    lookup = row["lookup"] or {}
    candidates = lookup.get("candidates", [])
    origin = case["payload"]["origin"]
    if "lookup" in case:
        return any(s["entry_type"] == "public_place" and pos(s) == pos(origin)
                   and s["name"] == case["lookup"]["query"] for s in candidates)
    if "nearby" in case:
        selected = origin["stop_id"]
        point = case["nearby"]
        names = dict(ref.bus.execute("SELECT stop_id,name FROM stops"))
        expected = sorted((round(metres(stop, point)), names[sid] or "Indexed stop", sid)
                          for sid, stop in ref.stops.items())
        nearest = [s for s in expected if s[0] <= 1800][:point["limit"]]
        return (lookup.get("status") == "ok" and lookup["mode"] == "bus"
                and lookup["radius_m"] == 1800 and pos(lookup) == pos(point)
                and any(s["stop_id"] == selected for s in candidates)
                and [(s["distance_m"], s["name"], s["stop_id"]) for s in candidates] == nearest
                and all(pos(ref.stops[s["stop_id"]]) == pos(s) for s in candidates)
                and board_ok(ref, selected, names[selected], case["payload"]["depart_at"], row["board"] or {}))
    return True


def response_matches(result, query, recommended):
    """Check request scope and selection separately from the path evidence."""
    try:
        choice = 0 if result["journeys"] else None
        decision = result["decision"]
        return (result["status"] == ("ok" if choice == 0 else
                                    "partial_no_option" if result["coverage"]["search_truncated"] else "no_route")
                and result["network"] == "automatic" and result["live_requested"] is False
                and result["live_status"] == "not_evaluated" and result["saved_profile"] is False
                and result["allow_transfer"] is query["allow_transfer"]
                and result["depart_at"] == query["depart_at"] and result["arrive_by"] == query.get("arrive_by")
                and all(matches_point(result[side], query[side]) for side in ("origin", "destination"))
                and result["selected"] == decision["schedule_best_index"] == choice
                and result["recommended_index"] == decision["recommended_index"] == recommended)
    except (KeyError, TypeError, AttributeError):
        return False


def score(ref, case, row):
    query = case["payload"]
    result = row["result"]
    options = result.get("journeys", [])
    errors = []
    valid = []
    ordering = []
    changes = 0
    checked = 0
    walk_mismatches = 0
    for i, journey in enumerate(options):
        try:
            transfer = len(journey["legs"]) == 2
            changes += int(transfer)
            arrival = itinerary(ref, query, journey)
            walk_seconds = sum(w["elapsed_seconds"] for w in journey["walks"])
            # Separate diagnostic. Legacy summaries sometimes excluded gap
            # allowances even when each leg and the final arrival included them.
            walk_mismatches += int(walk_seconds != journey["total_walk_estimated_seconds"])
            valid.append((i, arrival))
            ordering.append((arrival, max(0, len(journey["legs"])-1), walk_seconds))
            checked += int(transfer)
        except (AttributeError, KeyError, TypeError, IndexError, ValueError, OverflowError, struct.error) as exc:
            errors.append([i, str(exc)])
    best = min((t for _, t in valid), default=None)
    seconds = int((best - instant(query["depart_at"])).total_seconds()) if best else None
    deadline = query.get("arrive_by")
    recommended = 0 if best and (not deadline or best <= instant(deadline)) else None
    scope = response_matches(result, query, recommended)
    # Compare every returned pair. A walking subtotal reported by the
    # product cannot serve as an independent tie-break oracle.
    ranking = scope and not errors and ordering == sorted(ordering)
    try:
        ok = lookup_ok(ref, case, row)
    except (AttributeError, KeyError, TypeError, IndexError, ValueError, OverflowError):
        ok = False
    coverage = result.get("coverage", {})
    return {
        "id": case["id"], "kind": case["kind"], "split": case["split"],
        "ms": round(row["elapsed_ms"], 2), "options": len(options),
        "success": bool(ok and scope and valid), "lookup": ok, "ranking": ranking, "scope": scope,
        "truncated": bool(coverage.get("search_truncated")), "timeout": time_limit(coverage),
        "changes": changes, "checked_changes": checked, "walk_mismatches": walk_mismatches,
        "invalid": len(errors), "errors": errors, "best_seconds": seconds, "ceiling": case["ceiling"],
        "within_witness": any(i == 0 and options[i]["total_elapsed_seconds"] <= case["ceiling"]
                              for i, _ in valid),
        "recommended": result.get("recommended_index") is not None,
    }


def summary(rows):
    times = sorted(r["ms"] for r in rows)
    counts = ("options", "success", "within_witness", "changes", "checked_changes", "invalid",
              "truncated", "timeout", "lookup", "ranking", "scope", "walk_mismatches")
    result = {key: sum(int(x[key]) for x in rows) for key in counts}
    result.update(cases=len(rows), coverage=sum(bool(r["options"]) for r in rows),
                  median_ms=round(statistics.median(times), 2), p95_ms=times[math.ceil(.95*len(times))-1])
    return result


def evaluate(label, split):
    frozen=json.loads((HOME/"freeze.json").read_text())
    manifest=HOME/"manifest.json"
    require(digest(manifest)==frozen["manifest"] and digest(HOME/"PROTOCOL.md")==frozen["protocol"], "freeze")
    data=json.loads(manifest.read_text())
    cases={c["id"]:c for c in data["cases"] if c["split"]==split}
    tag=label+"-"+split
    actual=[json.loads(line) for line in (HOME/(tag+".jsonl")).read_text().splitlines()]
    require(list(cases) == [r["id"] for r in actual], "Missing or reordered samples")
    version = {"baseline": "1.0.2", "candidate": "1.0.3"}[label]
    require(all(r["version"] == version and r["python"] == sys.version.split()[0] for r in actual),
            "Changed revision or interpreter")
    with ExitStack() as stack:
        ref=Reference(stack,Path("transitsense/web/basemap/hyderabad.geojson"))
        require(data["inputs"]==ref.fingerprints and all(r["manifest"]==frozen["manifest"] for r in actual),"source drift")
        results=[score(ref,cases[r["id"]],r) for r in actual]
    aggregate=summary(results)
    print(tag,aggregate,flush=True)
    with (HOME / (tag + "-scored.json")).open("x", encoding="utf-8") as out:
        json.dump({"summary":aggregate, "rows":results}, out, indent=2)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("freeze", help="Generate a new private sample once, before measuring")
    for name in ("measure", "score"):
        item = steps.add_parser(name)
        item.add_argument("label", choices=("baseline", "candidate"))
        item.add_argument("split", choices=("dev", "holdout"))
    steps.add_parser("summary", help="Combine both splits for each revision")
    args = parser.parse_args()
    sys.addaudithook(block_network)
    if args.step == "freeze":
        freeze()
    elif args.step == "measure":
        run(HOME, args.label, args.split)
    elif args.step == "score":
        evaluate(args.label, args.split)
    else:
        for label in ("baseline", "candidate"):
            rows = []
            for split in ("dev", "holdout"):
                report = HOME / f"{label}-{split}-scored.json"
                records = json.loads(report.read_text())["rows"]
                require(len(records) == (36 if split == "dev" else 12) and
                        all(row["split"] == split for row in records), "Unexpected split")
                rows.extend(records)
            require(len({row["id"] for row in rows}) == 48, "Missing or duplicated samples")
            print(label, summary(rows))


if __name__ == "__main__":
    main()
