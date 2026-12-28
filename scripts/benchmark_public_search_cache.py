"""Bounded, synthetic-only public stop search microbenchmark.

Runs actual ConsoleService dispatch, with a deterministic synthetic static
index and tiny public gazetteer. No network, provider, model, or personal
memory; results are full response fingerprints. Run separately against a
baseline and modified source tree to compare, never a real-device SLA.
"""
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sqlite3
import statistics
import tempfile
import time

from transitsense import places
from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA

QUERIES = (
    ("Ameerpet", False), ("Central", False), ("Café Garden", False),
    ("bus0000", False), ("bus0012", False), ("Rathifle", True),
    ("Amerpet", True), ("Central Gardne", True), ("Café Gardne", True),
    ("Unknownpublic", True), ("Public Park", False), ("హైదరాబాద్", False),
    ("Fixture", False),
)
SPECIAL_NAMES = ("Ameerpet", "Rathifile", "Central Garden", "Café Garden", "హైదరాబాద్")


def benchmark(rows=3500, repeats=3):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        path = root / "bus.sqlite3"
        geo = root / "public.geojson"
        geo.write_text(json.dumps({"type": "FeatureCollection", "features": [{
            "type": "Feature", "properties": {"name": "Public Park", "class": "suburb", "kind": "place"},
            "geometry": {"type": "Point", "coordinates": [78.44, 17.44]}
        }]}), encoding="utf-8")
        conn = sqlite3.connect(path)
        try:
            conn.executescript(SCHEMA)
            conn.executemany("INSERT INTO metadata VALUES (?,?)",
                             [("mode", "bus"), ("feed_version", "synthetic-benchmark-v1")])
            conn.execute("INSERT INTO routes VALUES (?,?,?)", ("R", "R", "R"))
            for i in range(rows):
                sid = f"bus{i:04d}"
                name = SPECIAL_NAMES[i] if i < len(SPECIAL_NAMES) else f"Fixture Zone {i:04d}"
                conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",
                             (sid, name, 17.44, 78.44+(i%100)*.0001, "", 0))
                conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)", (f"t{i}", "R", "calendar", "", 0))
                conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                             (f"t{i}", 1, sid, 100, 110, 1, 0, 0))
            conn.commit()
        finally:
            conn.close()
        old_geo = places.DATA_PATH
        places.DATA_PATH = geo
        places._read_catalog.cache_clear()
        try:
            service = ConsoleService(root, root / "memory.sqlite3")
            before = sha256(path.read_bytes()).hexdigest()
            batches = []
            fingerprints = []
            for _ in range(repeats+1):
                start = time.perf_counter()
                current = []
                for query, fuzzy in QUERIES:
                    result = service.dispatch("point-catalog", {"query":query, "suggestions":fuzzy})
                    assert result["status"] == "ok" and result["availability"]["bus_stops"] is True
                    current.append(sha256(json.dumps(result, ensure_ascii=True, sort_keys=True,
                                                     separators=(",", ":")).encode("utf-8")).hexdigest())
                batches.append(time.perf_counter()-start)
                fingerprints.append(current)
            assert all(f == fingerprints[0] for f in fingerprints)
            assert before == sha256(path.read_bytes()).hexdigest()
            assert not (root / "memory.sqlite3").exists()
            return {"scope":"synthetic static fixture, no OS-cache control; observational timings",
                    "rows":rows, "fixed_query_count":len(QUERIES), "repeat_batches":repeats,
                    "first_service_batch_seconds":round(batches[0],6),
                    "repeat_batch_seconds":[round(n,6) for n in batches[1:]],
                    "repeat_median_seconds":round(statistics.median(batches[1:]),6),
                    "full_response_sha256":fingerprints[0], "stable_responses":True,
                    "source_sha256":before, "source_unchanged":True,
                    "memory_created":False, "external_provider_requests":0, "model_calls":0}
        finally:
            places.DATA_PATH = old_geo
            places._read_catalog.cache_clear()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=3500, choices=(3500, 10000))
    parser.add_argument("--repeats", type=int, default=3, choices=(1, 2, 3))
    a = parser.parse_args()
    print(json.dumps(benchmark(a.rows, a.repeats), sort_keys=True, indent=2))
