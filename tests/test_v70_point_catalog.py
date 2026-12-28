"""Fixture tests for bounded local, typed public point search."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from transitsense import places, point_catalog
from transitsense.gtfs import SCHEMA


def point(name, lon=78.44, lat=17.44, cls="suburb"):
    return {
        "type": "Feature", "properties": {"name": name, "class": cls, "kind": "place"},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


class PointCatalogTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(temp) / "points.geojson"
        self.enterContext(patch.object(places, "DATA_PATH", self.path))
        self.addCleanup(places._read_catalog.cache_clear)
        self.write_places([point("Central"), point("Central Park", 78.45),
                           point("హైదరాబాద్", 78.5), point("Café Garden", 78.49)])
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(SCHEMA)
        self.conn.executemany("INSERT INTO metadata VALUES (?,?)", [
            ("mode", "bus"), ("feed_version", "fixture-v1"),
            ("private_source", "DO-NOT-EXPOSE")])

    def write_places(self, features):
        self.path.write_text(json.dumps({"type": "FeatureCollection", "features": features}),
                             encoding="utf-8")

    def stop(self, sid, name="Central", *, lat=17.43, lon=78.47,
             location=0, times=True, pickup=0, dropoff=0):
        self.conn.execute("INSERT INTO stops VALUES (?,?,?,?,?,?)",
                          (sid, name, lat, lon, "DO-NOT-EXPOSE", location))
        if times:
            self.conn.execute("INSERT OR IGNORE INTO routes VALUES (?,?,?)", ("R","R","R"))
            self.conn.execute("INSERT INTO trips VALUES (?,?,?,?,?)",
                              ("trip-"+sid,"R","schedule","",0))
            self.conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                              ("trip-"+sid, 1, sid, 123, 124, 1, pickup, dropoff))

    def search(self, query, limit=10):
        return point_catalog.search(query, limit, bus_conn=self.conn)

    def test_match_sources_are_distinct_and_coordinates_untouched(self):
        self.stop("s1", lat=17.4312345)
        self.stop("s2", lat=17.4381234)
        self.stop("s3", "Central Park Corner")
        r = self.search("  CENTRAL  ", 6)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["availability"], {"gazetteer": True, "bus_stops": True})
        self.assertEqual(r["candidates"][0], {"entry_type": "public_place",
                                             **places.search_places("Central")[0]})
        exact = [row for row in r["candidates"] if row["name"] == "Central"]
        self.assertEqual([row["entry_type"] for row in exact],
                         ["public_place", "indexed_bus_stop", "indexed_bus_stop"])
        stops = [row for row in exact if row["entry_type"] == "indexed_bus_stop"]
        self.assertEqual([row["stop_id"] for row in stops], ["s1", "s2"])
        self.assertEqual([row["lat"] for row in stops], [17.4312345, 17.4381234])
        self.assertIn("not addresses or verified entrances", r["note"])
        self.assertNotIn("DO-NOT-EXPOSE", json.dumps(r))

    def test_legacy_places_shape_unchanged_and_public_only_fields(self):
        self.stop("bus1")
        r = self.search("Central")
        expected_place = {"entry_type", "name", "kind", "lat", "lon", "source",
                          "source_date", "coordinate_basis"}
        expected_stop = {"entry_type", "name", "kind", "lat", "lon", "source",
                         "feed_version", "stop_id", "coordinate_basis"}
        for row in r["candidates"]:
            if row["entry_type"] == "public_place":
                self.assertEqual(set(row), expected_place)
                self.assertNotIn("stop_id", row)
            else:
                self.assertEqual(set(row), expected_stop)
                self.assertEqual(row["kind"], "bus_stop")
                self.assertEqual(row["source"], point_catalog.BUS_SOURCE)
                self.assertEqual(row["coordinate_basis"], "indexed_stop_coordinate")
        self.assertNotIn("entry_type", places.search_places("Central")[0])

    def test_exact_stop_id_only_not_partial_or_fuzzy(self):
        self.stop("CaSeExact", "Unrelated stop")
        self.assertEqual(self.search("CaSeExact")["candidates"][0]["stop_id"], "CaSeExact")
        self.assertEqual(self.search("caseexact")["candidates"], [])
        self.assertEqual(self.search("CaSeEx")["candidates"], [])

    def test_bad_source_rows_and_nonboarding_stops_excluded(self):
        self.stop("v", "Central Bus")
        self.stop("bad1", "Central <script>")
        self.stop("bad2", "Central\x01")
        self.stop("bad3", "Central " + "x"*200)
        self.stop("bad4", "Central", lat=16, lon=70)
        self.stop("bad5", "Central", location=1)
        self.stop("bad6", "Central", times=False)
        self.stop("bad7", "Central", pickup=1, dropoff=1)
        self.stop("bad8", "Central", pickup=2, dropoff=3)
        self.stop(" <bad> ", "Central")
        self.stop("bad\x01id", "Central")
        self.stop("too-long-"+("a"*250), "Central")
        self.stop("alight", "Central Alight", pickup=1, dropoff=0)
        r = self.search("Central")
        ids = {row["stop_id"] for row in r["candidates"]
               if row["entry_type"] == "indexed_bus_stop"}
        self.assertEqual(ids, {"v", "alight"})
        self.assertNotIn("bad", json.dumps(r))

    def test_ambiguous_static_id_never_returned(self):
        self.conn.execute("DROP TABLE stops")
        self.conn.execute("CREATE TABLE stops(stop_id TEXT,name TEXT,lat REAL,lon REAL,location_type INTEGER)")
        self.conn.executemany("INSERT INTO stops VALUES (?,?,?,?,?)",
                              [("dup", "Central", 17.44, 78.44, 0),
                               ("dup", "Different", 17.45, 78.45, 0)])
        self.conn.execute("INSERT INTO stop_times VALUES (?,?,?,?,?,?,?,?)",
                          ("t", 1, "dup", 100, 110, 1, 0, 0))
        self.assertFalse(any(row["entry_type"] == "indexed_bus_stop"
                             for row in self.search("Central")["candidates"]))

    def test_orphan_trip_or_route_cannot_establish_public_boarding_point(self):
        for sid in ("orphan_trip", "orphan_route", "valid"):
            self.stop(sid, "Central")
        self.conn.execute("DELETE FROM trips WHERE trip_id=?", ("trip-orphan_trip",))
        self.conn.execute("UPDATE trips SET route_id='outside' WHERE trip_id=?", ("trip-orphan_route",))
        result = self.search("Central")
        self.assertEqual([r["stop_id"] for r in result["candidates"]
                          if r["entry_type"] == "indexed_bus_stop"], ["valid"])

    def test_metadata_version_and_wrong_mode_fail_closed(self):
        self.stop("s1", "Central")
        for key, bad in (("mode", "metro"), ("feed_version", "https://PRIVATE/secret")):
            old = dict(self.conn.execute("SELECT key,value FROM metadata"))[key]
            self.conn.execute("UPDATE metadata SET value=? WHERE key=?", (bad, key))
            r = self.search("Central")
            self.assertFalse(r["availability"]["bus_stops"])
            self.assertTrue(r["availability"]["gazetteer"])
            self.assertNotIn("PRIVATE", json.dumps(r))
            self.conn.execute("UPDATE metadata SET value=? WHERE key=?", (old, key))

    def test_source_outages_independently_reported(self):
        self.stop("s1", "Central")
        r = point_catalog.search("Central")
        self.assertEqual(r["availability"], {"gazetteer": True, "bus_stops": False})
        self.path.unlink()
        r = self.search("Central")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["availability"], {"gazetteer": False, "bus_stops": True})
        self.assertEqual(r["candidates"][0]["stop_id"], "s1")
        r = point_catalog.search("Central")
        self.assertEqual(r["status"], "unavailable")
        self.assertEqual(r["candidates"], [])

    def test_corrupt_bus_index_is_unavailable_even_without_matches(self):
        self.conn.execute("DROP TABLE stop_times")
        r = self.search("Unknown")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["availability"], {"gazetteer": True, "bus_stops": False})

    def test_overlarge_row_budget_fails_closed(self):
        self.stop("A")
        self.stop("B")
        with patch.object(point_catalog, "MAX_INDEX_STOPS", 1):
            r = self.search("Central")
        self.assertFalse(r["availability"]["bus_stops"])
        self.assertTrue(all(row["entry_type"] == "public_place" for row in r["candidates"]))

    def test_unicode_match_and_shared_query_gate(self):
        self.stop("te", "హైదరాబాద్")
        self.stop("cafe", "Café Garden Corner")
        self.assertEqual({row["entry_type"] for row in self.search("హైదరాబాద్")["candidates"]},
                         {"public_place", "indexed_bus_stop"})
        self.assertEqual({row["entry_type"] for row in self.search("Cafe\u0301 Garden")["candidates"]},
                         {"public_place", "indexed_bus_stop"})
        for bad in (None, True, [], "<script>", "a\x00", "a\u202e", "A"*121):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.search(bad)
        for limit in (True, 0, -1, 21, 1.1, "2"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                self.search("Central", limit)
        for short in ("", "a", "???"):
            self.assertEqual(self.search(short)["candidates"], [])
            self.assertEqual(self.search(short)["availability"],
                             {"gazetteer": None, "bus_stops": None})

    def test_parameterized_stop_identity_and_no_mutation(self):
        malicious = "sql' ; DROP TABLE stops;--"
        self.stop(malicious, "Central")
        before = self.conn.total_changes
        self.assertEqual(self.search(malicious)["candidates"][0]["stop_id"], malicious)
        self.assertEqual(self.search("'; DROP TABLE stops; --")["candidates"], [])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM stops").fetchone()[0], 1)
        self.assertEqual(self.conn.total_changes, before)

    def test_result_limit_and_fresh_results(self):
        for s in range(12):
            self.stop(f"stop{s}", "Central")
        r = self.search("Central", 4)
        self.assertEqual(len(r["candidates"]), 4)
        r["candidates"][0]["name"] = "mutated"
        self.assertEqual(self.search("Central", 4)["candidates"][0]["name"], "Central")


if __name__ == "__main__":
    unittest.main()
