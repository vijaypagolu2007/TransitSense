"""Offline basemap asset integrity: no grid-only or network-only release."""
from collections import Counter
from pathlib import Path
import json
import hashlib
import math
import unittest

WEB = Path(__file__).resolve().parents[1] / "transitsense" / "web"
ASSET = WEB / "basemap" / "hyderabad.geojson"


class OfflineBasemapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This is a required release asset, not an optional test fixture.
        cls.data = json.loads(ASSET.read_text(encoding="utf-8"))
        cls.features = cls.data["features"]

    def test_actual_geography_not_placeholder(self):
        self.assertEqual(self.data["type"], "FeatureCollection")
        self.assertGreater(len(self.features), 1000)
        kinds = Counter(f["properties"]["kind"] for f in self.features)
        self.assertGreater(kinds["road"], 500, kinds)
        self.assertGreater(kinds["water"], 10, kinds)
        self.assertGreater(kinds["park"], 10, kinds)
        self.assertGreater(kinds["place"], 10, kinds)

    def test_source_manifest_matches_shipped_geography(self):
        source = json.loads((ASSET.parent / "SOURCE.json").read_text(encoding="utf-8"))
        self.assertEqual(source["output_sha256"], hashlib.sha256(ASSET.read_bytes()).hexdigest())
        self.assertEqual(source["output_size_bytes"], ASSET.stat().st_size)
        self.assertEqual(source["feature_counts"], dict(Counter(f["properties"]["kind"] for f in self.features)))
        self.assertIn("ODbL", source["license"])
        self.assertIn("OpenStreetMap contributors", source["attribution"])
        self.assertRegex(source["source_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(source["bbox_wgs84"], [78.2, 17.2, 78.7, 17.7])
        self.assertTrue((ASSET.parent / "README.md").is_file())
        self.assertIn("Open Database License", (ASSET.parent / "ODbL-1.0.txt").read_text(encoding="utf-8"))

    def test_journey_corridor_coverage_and_coordinate_integrity(self):
        road_coords = []
        def coordinates(value):
            if len(value) >= 2 and all(isinstance(x, (float, int)) and not isinstance(x, bool) for x in value):
                yield value
            else:
                for member in value:
                    yield from coordinates(member)
        for feature in self.features:
            self.assertEqual(feature["type"], "Feature")
            geometry = feature["geometry"]
            self.assertIn(geometry["type"], {"Point", "MultiPoint", "LineString", "MultiLineString", "Polygon", "MultiPolygon"})
            points = list(coordinates(geometry["coordinates"]))
            self.assertTrue(points)
            for lon, lat, *_ in points:
                self.assertTrue(math.isfinite(lon) and math.isfinite(lat))
                self.assertTrue(78.15 <= lon <= 78.75 and 17.15 <= lat <= 17.75, (lon, lat))
            if feature["properties"]["kind"] == "road":
                road_coords.extend(points)
        self.assertGreater(len(road_coords), 10000)
        # Include the real Route 280 corridor, rather than only a demo center.
        for lon, lat in ((78.50488, 17.43457), (78.68231, 17.45213)):
            self.assertTrue(any((x-lon)**2 + (y-lat)**2 < .001 for x, y, *_ in road_coords), (lon, lat))


if __name__ == "__main__":
    unittest.main()
