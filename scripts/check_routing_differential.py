"""Deterministic schedule differential with no real places, indexes or network.

Run by absolute path from each application root. Only the narrowing threshold
is changed for the two test paths. Deadlines and transfer limits stay intact.
"""
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
import sys
from unittest.mock import patch


EPOCH = datetime(2026, 12, 25, tzinfo=timezone(timedelta(hours=5, minutes=30)))
SEED = 3104
NETWORKS = 384


def make_network(db, schema, rng, case, clock):
    db.executescript(schema)
    db.execute("INSERT INTO calendar VALUES('S',1,1,1,1,1,1,1,'20261225','20261225')")
    # W is an entrance with stop times. It cannot be a transfer platform.
    db.executemany("INSERT INTO stops VALUES(?,?,17.4,78.5,NULL,?)",
                   [(s, s, 2 if s == "W" else 0) for s in "AXYZW"])
    gaps = {"X": rng.choice((300, 301, 601, 900, None)), "Y": rng.choice((300, 600, None))}
    for stop, minimum in gaps.items():
        db.execute("INSERT INTO transfers VALUES (?,?,?,?)",
                   (stop, stop, 2 if minimum else 3, minimum))
    db.executemany("INSERT INTO routes VALUES(?,?,?)", [(str(i),)*3 for i in range(6)])
    trips = {}
    for i in range(42):
        a, b = rng.choice((("A", "X"), ("A", "Y"), ("Y", "Z"), ("X", "Z"),
                           ("A", "W"), ("W", "Z"), ("A", "Z") if case % 3 else ("X", "Z")))
        # Exercise inclusive bounds, delayed express service and GTFS times over 24h.
        delta = (rng.choice((-1, 0, 1, 7199, 7200, 7201, rng.randrange(7200))) if i < 12
                 else rng.choice((rng.randrange(7300, 68000), 86400, 86401)))
        start = max(0, clock + delta)
        trips[str(i)] = (a, b, start, start + rng.randrange(60, 8800), rng.randrange(8) == 0)
    order = list(trips)
    rng.shuffle(order)
    for key in order:
        a, b, start, end, blocked = trips[key]
        db.execute("INSERT INTO trips VALUES(?,?,'S','Z',0)", (key, str(rng.randrange(6))))
        db.executemany("INSERT INTO stop_times VALUES(?,?,?,?,?,1,?,0)",
                       [(key, 1, a, start, start, int(blocked)), (key, 2, b, end, end, 0)])
    db.commit()
    db.execute("PRAGMA query_only=ON")
    return gaps, trips


def enumerate_options(trips, gaps, clock, transfers):
    """Exhaust all allowed one- and two-leg paths using only the input tuples."""
    eligible = {k: v for k, v in trips.items() if not v[4] and clock <= v[2] <= clock + 86400}
    results = {}
    for key, (a, b, _, end, _) in eligible.items():
        if a != "A":
            continue
        if b == "Z":
            results[(key,)] = (end, 0)
        elif transfers and gaps.get(b) is not None:
            for other, (c, d, start, arrival, _) in eligible.items():
                if c == b and d == "Z" and start >= end + gaps[b]:
                    results[key, other] = (arrival, 1)
    return results


def elapsed(value):
    return (datetime.fromisoformat(value) - EPOCH).total_seconds()


def matches(journey, valid, trips):
    legs = journey["legs"]
    key = tuple(leg["trip_id"] for leg in legs)
    if key not in valid or journey["transfers"] != len(legs) - 1:
        return False
    for leg in legs:
        a, b, start, end, _ = trips[leg["trip_id"]]
        if (leg["from_stop_id"], leg["to_stop_id"], elapsed(leg["departure"]),
                elapsed(leg["arrival"])) != (a, b, start, end):
            return False
        if leg["service_date"] != EPOCH.date().isoformat():
            return False
    return True


def run(routing, limits, schema):
    counts = Counter()
    rng = random.Random(SEED)
    for case in range(NETWORKS):
        counts["networks"] += 1
        clock = (-1800, 8 * 3600, 23 * 3600 + 3400, 25 * 3600)[case % 4]
        when = EPOCH + timedelta(seconds=clock)
        with closing(sqlite3.connect(":memory:")) as db:
            gaps, trips = make_network(db, schema, rng, case, clock)
            for changes in (False, True):
                counts["requests"] += 1
                valid = enumerate_options(trips, gaps, clock, changes)
                counts["feasible"] += bool(valid)
                expected = min(valid.values(), default=None)
                options = dict(max_transfers=int(changes), same_stop_only=changes,
                               limit=rng.choice((1, 2, 3, 5)))
                for mode, threshold in (("early", 1), ("full", 1000)):
                    with limits.search(8), patch.object(routing, "EARLY_SCAN_MIN_TRIPS", threshold):
                        limits.configure_read(db)
                        try:
                            with patch.object(routing, "_schedule_scan", wraps=routing._schedule_scan) as scan:
                                reply = routing.plan_journeys(db, "A", "Z", when, **options)
                            counts["widened"] += scan.call_count > 1
                        finally:
                            db.set_progress_handler(None, 0)
                            db.rollback()
                    partial = (reply.get("same_stop_transfer_search", {}).get("truncated", False)
                               or reply.get("coverage", {}).get("search_truncated", False))
                    counts["partial"] += int(partial)
                    journeys = reply["journeys"]
                    counts[mode + "_options"] += len(journeys)
                    counts[mode + "_changes"] += sum(len(j["legs"]) == 2 for j in journeys)
                    correct = all(matches(j, valid, trips) for j in journeys)
                    best = ((elapsed(journeys[0]["legs"][-1]["arrival"]), journeys[0]["transfers"])
                            if journeys else None)
                    counts["mismatches"] += int(not correct or best != expected)
                    if partial or not correct or best != expected:
                        print("Check seed", SEED, "case", case, "transfers", changes, "mode", mode)
    return dict(counts)


def main():
    root = Path.cwd().resolve()
    sys.path[:0] = [str(root), str(root / "tests")]
    from scripts.benchmark_routing import block_network
    sys.addaudithook(block_network)
    from test_routing import SCHEMA
    from transitsense import __version__, routing, search_limits
    if Path(routing.__file__).resolve().parents[1] != root:
        raise SystemExit("Run from the application source root.")
    counts = run(routing, search_limits, SCHEMA)
    print(json.dumps(dict(version=__version__, seed=SEED, **counts), sort_keys=True))
    if counts["mismatches"] or counts["partial"] or not counts["widened"]:
        raise SystemExit("Schedule differential failed.")


if __name__ == "__main__":
    main()
