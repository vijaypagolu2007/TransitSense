import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from transitsense import places
from transitsense.map_geometry import inside_bbox


def feature(name, kind, cls, typ, coordinates):
    return {
        "type": "Feature",
        "properties": {"name": name, "kind": kind, "class": cls},
        "geometry": {"type": typ, "coordinates": coordinates},
    }


class TestBundledPlaces(unittest.TestCase):
    def test_known_public_features_and_provenance(self):
        for name, kind, basis in [
            ("Hussain Sagar", "lake", "representative_point"),
            ("Durgam Cheruvu", "lake", "representative_point"),
            ("Lumbini Park", "park", "representative_point"),
            ("Ameerpet", "suburb", "source_point"),
            ("Gachibowli", "suburb", "source_point"),
            ("HITEC City", "suburb", "source_point"),
        ]:
            with self.subTest(name=name):
                row = places.search_places(name, 1)[0]
                self.assertEqual(row["name"], name)
                self.assertEqual(row["kind"], kind)
                self.assertEqual(row["coordinate_basis"], basis)
                self.assertTrue(inside_bbox(row["lat"], row["lon"]))
                self.assertEqual(row["source"], "OpenStreetMap")
                self.assertEqual(row["source_date"], "2026-12-25")
                self.assertNotIn("address", row)
                self.assertNotIn("stop_id", row)
        self.assertIn("not entrances", places.PLACE_SEARCH_NOTE)

    def test_absent_landmark_is_not_invented_from_road_names(self):
        self.assertEqual(places.search_places("Charminar"), [])
        self.assertEqual(places.search_places("Osmania University"), [])
        self.assertEqual(places.search_places("not a real place xzy98"), [])

    def test_rank_and_limit(self):
        self.assertEqual(places.search_places("  HUSSAIN  SAGAR  ", 1)[0]["name"], "Hussain Sagar")
        self.assertEqual(places.search_places("ameer", 1)[0]["name"], "Ameerpet")
        self.assertLessEqual(len(places.search_places("hospital", 5)), 5)
        rows = places.search_places("Secunderabad")
        exact = [r for r in rows if r["name"] == "Secunderabad"]
        self.assertEqual({r["kind"] for r in exact}, {"city", "bus_station"})

    def test_duplicate_point_area_merges(self):
        rows = places.search_places("Shilparamam")
        self.assertEqual(sum(r["name"].casefold() == "shilparamam" for r in rows), 1)

    def test_input_validation(self):
        for bad in (None, True, [], "a"*121, "<script>", "ok\x00", "a\u202eb"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                places.search_places(bad)
        for bad in (True, 0, -1, 21, 1.2, "2"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                places.search_places("Hussain Sagar", bad)
        for query in ("", "a", "     ", "???", "'; DROP TABLE places; --"):
            self.assertEqual(places.search_places(query), [])
        # Search results are fresh dicts, not mutable cached records.
        row=places.search_places("Ameerpet",1)[0]
        row["name"]="changed"
        self.assertEqual(places.search_places("Ameerpet",1)[0]["name"],"Ameerpet")


class TestGazetteerFixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"places.geojson"
        self.patcher = patch.object(places, "DATA_PATH", self.path)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.addCleanup(places._read_catalog.cache_clear)

    def write(self, rows):
        self.path.write_text(json.dumps({"type": "FeatureCollection", "features": rows}), encoding="utf-8")

    def test_unicode_bbox_and_feature_allowlist(self):
        self.write([
            feature("హైదరాబాద్", "place", "city", "Point", [78.49,17.41]),
            feature("Café Garden", "park", "garden", "Polygon", [
                [[78.45,17.40],[78.46,17.40],[78.46,17.41],[78.45,17.41],[78.45,17.40]],
            ]),
            feature("Private House", "urban", "residential", "Polygon", [
                [[78.45,17.40],[78.46,17.40],[78.46,17.41],[78.45,17.41],[78.45,17.40]],
            ]),
            feature("Road Place", "road", "primary", "LineString", [[78.45,17.4],[78.46,17.41]]),
            feature("Bad outside", "place", "city", "Point", [76,16]),
            feature("Invalid", "place", "city", "Point", [True,17.4]),
            feature("NaN", "place", "city", "Point", [78.5,float("nan")]),
            feature("Invalid geometry", "water", "lake", [], []),
            feature("<img>", "place", "city", "Point", [78.5,17.4]),
        ])
        self.assertEqual(places.search_places("హైదరాబాద్")[0]["name"], "హైదరాబాద్")
        self.assertEqual(places.search_places("Cafe\u0301 Garden")[0]["name"], "Café Garden")
        for q in ("Private House", "Road Place", "Bad outside", "Invalid", "NaN"):
            self.assertEqual(places.search_places(q), [])

    def test_polygon_hole_anchor_stays_inside(self):
        outer = [[78.4,17.4],[78.44,17.4],[78.44,17.44],[78.4,17.44],[78.4,17.4]]
        hole = [[78.415,17.415],[78.425,17.415],[78.425,17.425],[78.415,17.425],[78.415,17.415]]
        self.write([feature("Lake with island", "water", "lake", "Polygon", [outer,hole])])
        result=places.search_places("Lake with island",1)[0]
        x,y=result["lon"],result["lat"]
        self.assertTrue(places._contains(outer,x,y))
        self.assertFalse(places._contains(hole,x,y))
        self.assertEqual(result["coordinate_basis"],"representative_point")

    def test_multipolygon_largest_valid_anchor(self):
        small=[[[78.42,17.42],[78.421,17.42],[78.421,17.421],[78.42,17.421],[78.42,17.42]]]
        large=[[[78.45,17.42],[78.46,17.42],[78.46,17.43],[78.45,17.43],[78.45,17.42]]]
        self.write([feature("Park patches", "park", "park", "MultiPolygon", [small,large])])
        row=places.search_places("Park patches",1)[0]
        self.assertTrue(places._contains(large[0],row["lon"],row["lat"]))

    def test_missing_corrupt_replaced_data_fail_closed(self):
        with self.assertRaises(places.PlaceDataUnavailable):
            places.search_places("Ameerpet")
        self.write([feature("Ameerpet", "place", "suburb", "Point", [78.44,17.43])])
        self.assertEqual(len(places.search_places("Ameerpet")),1)
        self.path.unlink()
        with self.assertRaises(places.PlaceDataUnavailable):
            places.search_places("Ameerpet")
        self.path.write_text("not-json",encoding="utf-8")
        with self.assertRaises(places.PlaceDataUnavailable):
            places.search_places("Ameerpet")
        self.write([feature("Other place", "place", "city", "Point", [78.45,17.44])])
        self.assertEqual(places.search_places("Ameerpet"), [])


if __name__ == "__main__":
    unittest.main()
