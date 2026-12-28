"""V38 public-static cache parity and source generation controls."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from transitsense import places, point_catalog, point_discovery
from transitsense.console import ConsoleService
from transitsense.gtfs import SCHEMA, open_index


class CatalogueCacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "bus.sqlite3"
        self.memory = self.root / "memory.sqlite3"
        self.geo = self.root / "public.geojson"
        self.geo.write_text(json.dumps({"type": "FeatureCollection", "features": [{
            "type": "Feature", "properties": {"name": "Public Park", "class": "suburb", "kind": "place"},
            "geometry": {"type": "Point", "coordinates": [78.44, 17.44]}
        }]}), encoding="utf-8")
        self.enterContext(patch.object(places, "DATA_PATH", self.geo))
        self.addCleanup(places._read_catalog.cache_clear)
        self.make_source(self.path)
        self.service = ConsoleService(self.root, self.memory)

    def make_source(self, path, name="Ameerpet", version="fixture-v1"):
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript(SCHEMA)
            conn.executemany("INSERT INTO metadata VALUES (?,?)", [
                ("mode", "bus"), ("feed_version", version),
                ("private_source", "PRIVATE-METADATA")])
            conn.execute("INSERT INTO routes VALUES (?,?,?)", ("R", "R", "R"))
            for i, stop_name in enumerate((name, "Rathifile", "Central Garden", "Ameerpet")):
                conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",
                             (f"bus{i}", stop_name, 17.44, 78.44+i*.001, "PRIVATE-METADATA", 0))
                conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)", (f"trip{i}", "R", "calendar", "", 0))
                conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                             (f"trip{i}", 1, f"bus{i}", 100, 110, 1, 0, 0))

    def request(self, query, fuzzy=False):
        return self.service.dispatch("point-catalog", {"query": query, "suggestions": fuzzy})

    def uncached(self, query, fuzzy=False):
        conn = open_index(self.path)
        try:
            return (point_discovery.search if fuzzy else point_catalog.search)(query, bus_conn=conn)
        finally:
            conn.close()

    def test_warm_results_byte_identical_and_private_query_not_retained(self):
        requests = [("Ameerpet", False), ("Amerpet", True), ("bus0", False),
                    ("Rathifle", True), ("central", False), ("Public", False),
                    ("NotAPublicName", True), ("bus", False)]
        before = sha256(self.path.read_bytes()).hexdigest()
        with patch.object(point_catalog, "_prepare_stops", wraps=point_catalog._prepare_stops) as prepare:
            first = [self.request(q, f) for q, f in requests]
            repeat = [self.request(q, f) for q, f in requests]
            self.assertEqual(prepare.call_count, 1)
        self.assertEqual(first, repeat)
        self.assertEqual(first, [self.uncached(q, f) for q, f in requests])
        cached = repr(self.service._public_stop_cache[1])
        self.assertNotIn("NotAPublicName", cached)
        self.assertNotIn("PRIVATE-METADATA", cached)
        self.assertFalse(self.memory.exists())
        self.assertEqual(before, sha256(self.path.read_bytes()).hexdigest())

    def test_cache_snapshot_returns_fresh_result_dicts(self):
        first = self.request("bus0")
        first["candidates"][0]["name"] = "changed by caller"
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "Ameerpet")

    def test_same_mtime_change_invalidates(self):
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "Ameerpet")
        old = self.path.stat()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE stops SET name='Different' WHERE stop_id='bus0'")
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(self.path.stat().st_mtime_ns, old.st_mtime_ns)
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "Different")

    def test_same_size_mtime_inode_replacement_invalidates(self):
        self.request("bus0")
        old = self.path.stat()
        temp = self.root / "new.sqlite3"
        self.make_source(temp, "Nampally")
        os.utime(temp, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(temp.stat().st_size, old.st_size)
        temp.replace(self.path)
        self.assertEqual(self.path.stat().st_mtime_ns, old.st_mtime_ns)
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "Nampally")

    def test_journal_not_ready_then_recovers(self):
        self.request("bus0")
        conn = sqlite3.connect(self.path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("UPDATE stops SET name='Nampally' WHERE stop_id='bus0'")
            conn.commit()
            pending = self.request("bus0")
            self.assertFalse(pending["availability"]["bus_stops"])
            self.assertIsNone(self.service._public_stop_cache)
            self.assertTrue(pending["availability"]["gazetteer"])
        finally:
            conn.close()
        # Static source indexes use DELETE mode. An index deliberately left
        # in WAL mode may recreate a sidecar on read; require a quiescent
        # source, rather than treating a sidecar as safe because it is empty.
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("PRAGMA journal_mode=DELETE")
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "Nampally")

    def test_mid_request_source_change_discards_bus_results(self):
        self.request("bus0")
        original = point_catalog.search

        def changed(*args, **kwargs):
            result = original(*args, **kwargs)
            if kwargs.get("bus_conn") is not None:
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    conn.execute("UPDATE stops SET name='After' WHERE stop_id='bus0'")
            return result

        with patch.object(point_catalog, "search", side_effect=changed):
            result = self.request("bus0")
        self.assertFalse(result["availability"]["bus_stops"])
        self.assertIsNone(self.service._public_stop_cache)
        self.assertEqual(self.request("bus0")["candidates"][0]["name"], "After")

    def test_retained_sql_eligibility_gate(self):
        self.request("bus0")
        # A supplied frozen snapshot alone cannot establish boarding eligibility.
        snap = self.service._public_stop_cache[1]
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("DELETE FROM trips WHERE trip_id='trip0'")
            result = point_catalog.search("bus0", bus_conn=conn, prepared=snap)
            self.assertEqual(result["candidates"], [])
        self.assertEqual(self.request("bus0")["candidates"], [])

    def test_row_budget_and_wrong_version_fail_closed(self):
        self.request("bus0")
        with patch.object(point_catalog, "MAX_INDEX_STOPS", 2):
            self.assertFalse(self.request("bus0")["availability"]["bus_stops"])
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE metadata SET value='malformed/url' WHERE key='feed_version'")
        self.assertFalse(self.request("bus0")["availability"]["bus_stops"])

    def test_concurrent_dispatch_one_preparation_and_equal_results(self):
        with patch.object(point_catalog, "_prepare_stops", wraps=point_catalog._prepare_stops) as prepare:
            with ThreadPoolExecutor(max_workers=5) as executor:
                futures = [executor.submit(self.request, "Amerpet", True) for _ in range(10)]
                results = [f.result(timeout=10) for f in futures]
            self.assertEqual(prepare.call_count, 1)
        self.assertTrue(results[0]["suggestions"])
        self.assertTrue(all(r == results[0] for r in results))
        self.assertFalse(self.memory.exists())


if __name__ == "__main__":
    unittest.main()
