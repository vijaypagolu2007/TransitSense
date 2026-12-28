"""Explicit bounded aggregate live-source observation; never a fleet/service claim.

Run only when a live measurement is wanted (one to three samples):
  python -B -m scripts.observe_source_health --live --index PATH --samples 1
  python -B -m scripts.observe_source_health --live --index PATH --samples 3 --output REPORT_OUTSIDE_PROJECT.json

The exact pinned bus schedule index is read-only. Each sample requests each of
status, vehicle positions and trip updates once, then uses the production map
and source-health parsers over that in-memory memo. No network retry, model,
memory, coordinate/vehicle/trip/route ID export or cross-feed identity joins.
Repeated observations are not unique vehicles or actual service coverage.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

from transitsense import evidence, map_snapshot, source_health
from transitsense.live import get_json

PINNED_VERSION = "20260901"
PINNED_SHA256 = "11b1164914ad1d6480df7911d68a04f05e9e16788ab048547feb38343edc0c9c"
INTERVAL_SECONDS = 46
SOURCE_PAIRS = (
    ("status", map_snapshot.BUS_STATUS),
    ("positions", evidence.POSITIONS),
    ("trip_updates", evidence.UPDATES),
)
ROOT = Path(__file__).resolve().parents[1]
_METHOD = (
    "Explicit fixed-source aggregate observation. Each completed sample attempts status, positions "
    "and trip updates once; samples are separated by at least 46 seconds after completion. "
    "Neither provider health nor a static route association establishes actual service, boarding or ETA."
)


class SamplerError(ValueError):
    """Safe fixed diagnostics; no underlying path or provider exception is exposed."""


def pinned_version(conn):
    """Bind only to the known bus source generation, not a user-supplied variant."""
    try:
        rows = conn.execute(
            "SELECT key,value FROM metadata WHERE key IN ('mode','feed_version','sha256')").fetchall()
        meta = dict(rows)
        if (len(rows) != 3 or meta != {"mode": "bus", "feed_version": PINNED_VERSION,
                                      "sha256": PINNED_SHA256}):
            raise SamplerError("The selected bus index is not the exact pinned source generation.")
        return PINNED_VERSION
    except (sqlite3.Error, TypeError, ValueError) as exc:
        if isinstance(exc, SamplerError):
            raise
        raise SamplerError("Unable to verify the pinned bus index.") from None


def _epoch(clock):
    value = clock()
    if type(value) is not int or source_health.canonical_epoch(value) is None:
        raise SamplerError("Invalid observation clock; sampling stopped.")
    return value


def _monotonic(clock):
    value = clock()
    if type(value) not in (int, float) or not 0 <= value < float("inf"):
        raise SamplerError("Invalid interval clock; sampling stopped.")
    return value


def _require_guard(guard):
    if guard is not None:
        try:
            valid = guard()
        except Exception:
            valid = False
        if valid is not True:
            raise SamplerError("Local schedule source changed; sampling stopped.")


def _sample(conn, version, fetcher, clock, guard, previous_epoch=None):
    """Return only a projected record and fixed per-attempt outcomes."""
    from transitsense import source_observability

    memo = {}
    outcomes = {}
    _require_guard(guard)
    started = _epoch(clock)
    last = started
    if previous_epoch is not None and started < previous_epoch:
        raise SamplerError("Observation clock moved backwards; sampling stopped.")
    try:
        for label, url in SOURCE_PAIRS:
            _require_guard(guard)
            # Every source is independent evidence; status rejection is not a
            # reason to infer or skip a source in this explicit diagnostic.
            try:
                memo[url] = fetcher(url)
                outcomes[label] = "returned" if memo[url] is not None else "unavailable"
            except Exception:
                memo[url] = None
                outcomes[label] = "unavailable"
            stamp = _epoch(clock)
            if stamp < last:
                raise SamplerError("Observation clock moved backwards; sampling stopped.")
            last = stamp
        _require_guard(guard)
        # No new upstream calls from the production parser. For rejected
        # status, the map may choose not to consume positions; all attempted
        # sources still appear independently in the diagnostic below.
        snap = map_snapshot.snapshot(lambda url: memo[url], last, conn, [], clock=lambda: last)
        snap["source_health"] = source_health.diagnose(
            memo[map_snapshot.BUS_STATUS], memo[evidence.POSITIONS], memo[evidence.UPDATES],
            now=last, expected_version=version)
        completed = _epoch(clock)
        if completed < last:
            raise SamplerError("Observation clock moved backwards; sampling stopped.")
        _require_guard(guard)
        projected = source_observability.project_snapshot(
            snap, expected_version=version, completed_at=completed)
        return projected, outcomes, completed
    finally:
        # Never retain raw provider records between samples or persist them.
        memo.clear()


def observe(conn, samples=1, *, fetcher, clock=None, sleeper=None, monotonic=None, guard=None):
    """Run at most three explicit samples; a caller must supply a fetcher.

    CLI supplies only the fixed production getter after --live opt-in. Unit
    tests inject fake sources and clocks; importing this module requests nothing.
    """
    from transitsense import source_observability

    if type(samples) is not int or not 1 <= samples <= 3:
        raise SamplerError("Choose one, two or three samples.")
    if not callable(fetcher):
        raise SamplerError("An explicit observation fetcher is required.")
    clock = clock or (lambda: int(time.time()))
    sleeper = sleeper or time.sleep
    monotonic = monotonic or time.monotonic
    version = pinned_version(conn)
    _require_guard(guard)
    records, attempts = [], []
    completed_epoch = None
    previous_monotonic = None
    for _ in range(samples):
        if previous_monotonic is not None:
            before = _monotonic(monotonic)
            if before < previous_monotonic:
                raise SamplerError("Interval clock moved backwards; sampling stopped.")
            remaining = INTERVAL_SECONDS - (before - previous_monotonic)
            if remaining > 0:
                sleeper(remaining)
            after = _monotonic(monotonic)
            if after < before or after - previous_monotonic < INTERVAL_SECONDS:
                # Do not retry the wait or issue another request.
                raise SamplerError("Required observation interval did not elapse; sampling stopped.")
        sample_start = _monotonic(monotonic)
        record, outcomes, completed_epoch = _sample(
            conn, version, fetcher, clock, guard, completed_epoch)
        finished = _monotonic(monotonic)
        if finished < sample_start:
            raise SamplerError("Interval clock moved backwards; sampling stopped.")
        previous_monotonic = finished
        records.append(record)
        attempts.append(outcomes)
    _require_guard(guard)
    return {"method": _METHOD, "samples_requested": samples, "samples_completed": len(records),
            "minimum_interval_seconds": INTERVAL_SECONDS,
            "source_attempts": len(records) * len(SOURCE_PAIRS),
            "request_outcomes": attempts,
            "observability": source_observability.summarize(records)}


def _index_signature(path):
    try:
        if any(path.with_name(path.name + suffix).exists() for suffix in ("-journal", "-wal")):
            raise SamplerError("A local source has an active write journal; sampling stopped.")
        if not path.is_file():
            raise SamplerError("Pinned bus index missing.")
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
    except OSError:
        raise SamplerError("Unable to inspect the pinned bus index.") from None


def _report_destination(value):
    if value is None:
        return None
    try:
        original = Path(value).expanduser()
        if original.exists() or original.is_symlink():
            raise SamplerError("Output already exists; choose a new report path.")
        path = original.resolve()
        if path == ROOT or ROOT in path.parents:
            raise SamplerError("Choose a report path outside the project directory.")
        if not path.parent.is_dir():
            raise SamplerError("Report parent directory must already exist.")
        return path
    except (OSError, RuntimeError):
        raise SamplerError("Unable to validate the report destination.") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Explicitly permit fixed public source requests")
    parser.add_argument("--index", type=Path, required=True, help="Existing exact pinned bus SQLite index")
    parser.add_argument("--samples", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--output", type=Path, help="New report path outside the project; no overwrite")
    args = parser.parse_args(argv)
    if not args.live:
        parser.exit(2, "No live observation made. Add --live to authorize the bounded fixed-source requests.\n")
    try:
        destination = _report_destination(args.output)  # before any upstream request
        path = args.index.expanduser().resolve()
        before = _index_signature(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.execute("PRAGMA query_only=ON")
            report = observe(conn, args.samples, fetcher=get_json,
                             guard=lambda: _index_signature(path) == before)
        encoded = json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
        if destination is not None:
            # Atomic exclusive claim; never replace a preexisting report.
            with destination.open("x", encoding="utf-8", newline="\n") as f:
                f.write(encoded)
        sys.stdout.write(encoded)
        return 0
    except SamplerError as exc:
        parser.exit(1, str(exc) + "\n")
    except Exception:
        parser.exit(1, "The bounded aggregate observation could not be completed. No raw provider data was retained.\n")


if __name__ == "__main__":
    raise SystemExit(main())
