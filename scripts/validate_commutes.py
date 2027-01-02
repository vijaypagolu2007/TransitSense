"""Offline, source-paired commute validation. See docs/validation_protocol.md.

Use this file by absolute path from each checkout. All per-case evidence stays
in this script's ignored review directory. Never collect a user's journey.
"""
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
import json
import math
from pathlib import Path
import sqlite3
import statistics
import sys

if __package__:
    from . import benchmark_routing as check
    from .commute_reference import CommuteReference, PLAN, SEED
    from .routing_reference import digest, require, sources
else:
    import benchmark_routing as check
    from commute_reference import CommuteReference, PLAN, SEED
    from routing_reference import digest, require, sources


ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".review" / "commutes-104"
VERSIONS = {"baseline": "1.0.3", "candidate": "1.0.4"}
BLOCKS = ("first", "second")
METHOD = ("validate_commutes.py", "commute_reference.py", "benchmark_routing.py", "routing_reference.py")


def write(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, indent=2, sort_keys=True, allow_nan=False)
        f.write("\n")


def read(name):
    return json.loads((HOME / name).read_text(encoding="utf-8"))


def fingerprints():
    return [digest(p) for p in [*sources(), check.MAP]]


def protocol():
    return {n: digest(ROOT / "scripts" / n) for n in METHOD}


def app_source():
    directory = Path("transitsense")
    return {p.as_posix(): digest(p) for p in sorted(directory.glob("*.py"))}


def freeze():
    require(not HOME.exists(), "Existing review. Use a new clean source copy.")
    with ExitStack() as stack:
        sample = CommuteReference(stack, check.MAP).sample()
    require(sample["inputs"] == fingerprints(), "Inputs changed during selection")
    HOME.mkdir(parents=True)
    write(HOME / "manifest.json", sample)
    write(HOME / "lock.json", dict(manifest=digest(HOME / "manifest.json"), method=protocol(),
                                  python=sys.version, sqlite=sqlite3.sqlite_version))
    print("Prepared 20 private timetable and geographic checks. No journeys measured.")


def locked():
    lock = read("lock.json")
    require(lock["method"] == protocol() and lock["python"] == sys.version
            and lock["sqlite"] == sqlite3.sqlite_version, "Changed evaluator or interpreter")
    require(lock["manifest"] == digest(HOME / "manifest.json"), "Case manifest changed")
    sample = read("manifest.json")
    require(sample["inputs"] == fingerprints() and sample["seed"] == SEED, "Changed input")
    cases = sample["cases"]
    require(len(cases) == len(PLAN) == 20 and all(
        c["id"] == f"C{i:02}" and c["kind"] == k and c["split"] == BLOCKS[int(i > 10)]
        for i, (c, (k, _, _)) in enumerate(zip(cases, PLAN), 1)), "Changed selection")
    return lock["manifest"], sample


def measure(label, block):
    manifest, sample = locked()
    sys.path.insert(0, str(Path.cwd()))
    import transitsense
    from transitsense.console import ConsoleService
    from transitsense.multimodal import INTERCHANGE_FILE
    require(Path(transitsense.__file__).resolve().parents[1] == Path.cwd().resolve()
            and transitsense.__version__ == VERSIONS[label], "Wrong application root or version")
    require(not Path(INTERCHANGE_FILE).exists(), "Isolate private interchange configuration")
    before = app_source()
    memory = HOME / "unused.sqlite3"
    require(not memory.exists(), "Unexpected memory file")
    bus, walk, shape = sources()
    clock = [None]
    calls = []

    def deny(*args, **kwargs):
        calls.append(True)
        raise RuntimeError("Live access disabled")

    service = ConsoleService(bus.parent, memory, clock=lambda: clock[0], live_factory=deny,
                             model_factory=deny, walk_dir=walk.parent, shape_dir=shape.parent)
    cases = [case for case in sample["cases"] if case["split"] == block]
    tag = f"{label}-{block}"
    with (HOME / (tag + ".jsonl")).open("x", encoding="utf-8", newline="\n") as f:
        for i, case in enumerate(cases, 1):
            clock[0] = datetime.fromisoformat(case["payload"]["depart_at"])
            row = check.collect(service, case)
            require(not calls and not memory.exists(), "Unexpected side effect")
            print(json.dumps(row, allow_nan=False, separators=(",", ":")), file=f, flush=True)
            print(tag, i, "of", len(cases), flush=True)
    require(before == app_source() and sample["inputs"] == fingerprints(), "Source drift during dispatch")
    write(HOME / (tag + ".json"), dict(manifest=manifest, version=VERSIONS[label], files=before,
                                      results=digest(HOME / (tag + ".jsonl"))))


def load_rows(label, manifest, cases):
    output, files = [], None
    for block in BLOCKS:
        tag = f"{label}-{block}"
        meta = read(tag + ".json")
        data = HOME / (tag + ".jsonl")
        require(meta["manifest"] == manifest and meta["version"] == VERSIONS[label]
                and meta["results"] == digest(data) and (files is None or files == meta["files"]),
                "Inconsistent measurement blocks")
        files = meta["files"]
        rows = [json.loads(s) for s in data.read_text(encoding="utf-8").splitlines()]
        require([r["id"] for r in rows] == [c["id"] for c in cases if c["split"] == block],
                "Missing, duplicate or reordered measurements")
        output.extend(rows)
    return output


def bounds(coverage):
    """Read top-level and nested search limits. Missing scope is unknown."""
    if not isinstance(coverage, dict) or type(coverage.get("search_truncated")) is not bool:
        return "unknown", False
    partial = coverage["search_truncated"]

    def interrupted(value):
        if not isinstance(value, dict):
            return False
        return (value.get("search_truncated") is True or bool(value.get("truncation_reason"))
                or bool(value.get("truncation_reasons")) or any(interrupted(v) for v in value.values()))

    hidden = not partial and interrupted(coverage)
    return ("partial" if partial or hidden else "complete"), hidden


def walk_checks(ref, query, journey):
    """Verify path continuity separately from itinerary eligibility and timing."""
    good = total = 0
    for w in journey.get("walks", ()):
        if w.get("type") == "exact_indexed_stop":
            continue
        total += 1
        try:
            legs, k = journey["legs"], w["kind"]
            start = (query["origin"] if k in ("direct", "access") else
                     ref.stops[legs[0 if k == "transfer" else -1]["to_stop_id"]])
            end = (query["destination"] if k in ("direct", "egress") else
                   ref.stops[legs[-1 if k == "transfer" else 0]["from_stop_id"]])
            check.walk_time(ref, w, start, end, datetime.fromisoformat(w["departure"]), k)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, OverflowError):
            continue
        good += 1
    return total, good


def assess(ref, case, row):
    result = row["result"]
    expected = case["expected"]["outcome"]
    positive = expected != "no_access"
    # score() uses only numeric ceilings. An unexpected boundary route fails
    # independently even if it otherwise has internally coherent timestamps.
    scored = check.score(ref, case if positive else dict(case, ceiling=0), row)
    coverage = result.get("coverage", {})
    scope, hidden = bounds(coverage)
    counts = [walk_checks(ref, case["payload"], j) for j in result.get("journeys", [])]
    decision = result.get("decision", {})
    reason = decision.get("reason", "").lower()
    disclosed = scope != "partial" or "incomplete" in reason or "partial" in reason
    refusal = (not positive and not scored["options"] and scored["scope"] and not scored["recommended"]
               and decision.get("edit_endpoint") == "origin" and bool(decision.get("next_step"))
               and "boarding" in reason and "1.8 km" in reason)
    return dict(scored, expected=expected, state=scope, hidden=hidden, disclosed=disclosed,
                correct_refusal=bool(refusal), walks=sum(x for x, _ in counts),
                verified_walks=sum(y for _, y in counts), reasons=coverage.get("truncation_reasons", []),
                deadline_ok=expected != "late" or (scored["success"] and not scored["recommended"]))


def summarize(rows):
    feasible = [r for r in rows if r["expected"] != "no_access"]
    times = sorted(r["ms"] for r in rows)
    counts = Counter(r["state"] for r in rows)
    keys = ("options", "invalid", "changes", "checked_changes", "walks", "verified_walks",
            "timeout", "hidden", "correct_refusal", "within_witness")
    result = {key: sum(int(r[key]) for r in rows) for key in keys}
    result.update(cases=len(rows), feasible=len(feasible), covered=sum(r["options"] > 0 for r in rows),
                  supported=sum(r["success"] for r in feasible), complete=counts["complete"],
                  partial=counts["partial"], unknown=counts["unknown"],
                  undisclosed=sum(not r["disclosed"] for r in rows),
                  failed_deadlines=sum(not r["deadline_ok"] for r in rows),
                  response_errors=sum(not r["ranking"] or not r["lookup"] or not r["scope"] for r in rows),
                  median_ms=round(statistics.median(times), 2), p95_ms=times[math.ceil(.95*len(times))-1])
    return result


def compare():
    manifest, sample = locked()
    cases = sample["cases"]
    evidence = {}
    with ExitStack() as stack:
        ref = CommuteReference(stack, check.MAP)
        require(ref.fingerprints == sample["inputs"], "Reference input changed")
        for case in cases:
            require(ref.check_witness(case) == case["expected"], "Reference evidence changed")
        for label in VERSIONS:
            replies = load_rows(label, manifest, cases)
            rows = [assess(ref, c, r) for c, r in zip(cases, replies)]
            evidence[label] = {"summary": summarize(rows), "rows": rows}
    require(sample["inputs"] == fingerprints(), "Input changed during verification")
    write(HOME / "comparison.json", evidence)
    print(json.dumps({k: v["summary"] for k, v in evidence.items()}, indent=2))


def main():
    sys.addaudithook(check.block_network)
    args = sys.argv[1:]
    if args == ["freeze"]:
        freeze()
    elif len(args) == 3 and args[0] == "measure" and args[1] in VERSIONS and args[2] in BLOCKS:
        measure(*args[1:])
    elif args == ["compare"]:
        compare()
    else:
        raise SystemExit("Use freeze, measure {baseline,candidate} {first,second}, or compare.")


if __name__ == "__main__":
    main()
