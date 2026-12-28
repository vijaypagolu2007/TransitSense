#!/usr/bin/env python3
"""Reproducible offline Hyderabad basemap extraction from an ODbL OSM PBF.

Developer-only: GDAL ogr2ogr 3.10+ with OSM + GeoJSONSeq drivers, Python 3.11+.
Download source once from SOURCE_URL; pin hash/date. No remote tile harvesting.
Usage: python scripts/build_offline_basemap.py source.osm.pbf --snapshot 2026-12-25
The generated standalone geographic dataset is ODbL 1.0, separate from app code.
"""
from __future__ import annotations
import argparse, collections, concurrent.futures, hashlib, json, os, pathlib, subprocess, tempfile, unicodedata

SOURCE_URL = "https://download.openstreetmap.fr/extracts/asia/india/telangana-latest.osm.pbf"
BBOX = [78.2, 17.2, 78.7, 17.7]  # west, south, east, north, WGS84
ROAD = {
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link", "residential",
    "unclassified", "living_street", "road", "service", "pedestrian",
}
MAIN_ROADS = ROAD - {"residential", "unclassified", "living_street", "road", "service", "pedestrian"}
RAIL = {"rail", "light_rail", "subway", "tram"}
WATERWAY = {"river", "canal", "stream", "drain"}
PARK_NATURAL = {"wood", "scrub", "grassland"}
PARK_LAND = {"forest", "grass", "meadow", "village_green", "recreation_ground", "allotments", "cemetery"}
PARK_LEISURE = {"park", "garden", "nature_reserve", "recreation_ground", "golf_course"}
URBAN_LAND = {"residential", "commercial", "industrial", "retail", "construction", "brownfield", "railway"}
WATER_LAND = {"reservoir", "basin"}
PLACE = {"city", "town", "suburb", "neighbourhood", "quarter", "village", "hamlet", "locality"}
TOURISM = {"attraction", "museum", "viewpoint", "zoo", "theme_park", "gallery"}
HISTORIC = {"monument", "fort", "castle", "memorial", "ruins"}
AMENITY = {"university", "hospital", "bus_station", "cinema", "theatre", "library", "townhall"}
CONFIG = """[general]
closed_ways_are_polygons=aeroway,amenity,boundary,building,craft,geological,historic,landuse,leisure,military,natural,office,place,shop,sport,tourism,waterway=riverbank
[points]
osm_id=no
attributes=name,name:en,place,tourism,historic,amenity
other_tags=no
[lines]
osm_id=no
attributes=name,name:en,highway,railway,waterway
other_tags=no
[multipolygons]
osm_id=no
attributes=name,name:en,natural,water,waterway,landuse,leisure,aeroway,amenity
other_tags=no
[multilinestrings]
osm_id=no
other_tags=no
[other_relations]
osm_id=no
other_tags=no
"""

def values_sql(column, values):
    return f"{column} IN (" + ",".join("'" + v + "'" for v in sorted(values)) + ")"

WHERE = {
    "lines": "(" + values_sql("highway", ROAD - {"service"}) + " OR (highway='service' AND name IS NOT NULL) OR "
    + values_sql("railway", RAIL) + " OR " + values_sql("waterway", WATERWAY) + ")",
    "multipolygons": "(natural='water' OR waterway='riverbank' OR "
    + values_sql("landuse", WATER_LAND | PARK_LAND | URBAN_LAND) + " OR "
    + values_sql("natural", PARK_NATURAL) + " OR "
    + values_sql("leisure", PARK_LEISURE) + " OR aeroway='aerodrome')",
    "points": "(name IS NOT NULL AND ("
    + values_sql("place", PLACE) + " OR " + values_sql("tourism", TOURISM)
    + " OR " + values_sql("historic", HISTORIC) + " OR " + values_sql("amenity", AMENITY) + "))",
}

def public_name(p):
    v = p.get("name_en") or p.get("name:en") or p.get("name") or ""
    return "".join(c for c in str(v) if unicodedata.category(c) not in {"Cc", "Cf"}).strip()[:120]

def classify(layer, p):
    if layer == "lines":
        if p.get("highway") in ROAD:
            return "road", p["highway"]
        if p.get("railway") in RAIL:
            return "rail", p["railway"]
        if p.get("waterway") in WATERWAY:
            return "water", p["waterway"]
    elif layer == "multipolygons":
        if p.get("natural") == "water" or p.get("waterway") == "riverbank" or p.get("landuse") in WATER_LAND:
            return "water", p.get("water") or p.get("landuse") or "waterbody"
        if p.get("leisure") in PARK_LEISURE:
            return "park", p["leisure"]
        if p.get("natural") in PARK_NATURAL:
            return "park", p["natural"]
        if p.get("landuse") in PARK_LAND:
            return "park", p["landuse"]
        if p.get("landuse") in URBAN_LAND:
            return "urban", p["landuse"]
        if p.get("aeroway") == "aerodrome":
            return "urban", "airport"
    else:
        for key, allowed in (("place", PLACE), ("tourism", TOURISM), ("historic", HISTORIC), ("amenity", AMENITY)):
            if p.get(key) in allowed:
                return "place", p[key]
    return None

def extract(source, config, work, layer):
    target = work / (layer + ".geojsonl")
    args = [
        "ogr2ogr", "-f", "GeoJSONSeq", "-oo", "CONFIG_FILE=" + str(config),
        "-oo", "MAX_TMPFILE_SIZE=256", "-lco", "COORDINATE_PRECISION=5",
        "-spat", *map(str, BBOX), "-clipsrc", *map(str, BBOX),
        "-where", WHERE[layer], "-skipfailures",
    ]
    if layer != "points":
        args += ["-simplify", "0.000025" if layer == "lines" else "0.00005"]
    args += [str(target), str(source), layer]
    env = {**os.environ, "CPL_TMPDIR": str(work)}
    subprocess.run(args, env=env, check=True)
    return layer, target

def coordinates_valid(coords):
    if not isinstance(coords, list) or not coords:
        return False
    if isinstance(coords[0], (int, float)):
        return len(coords) >= 2 and BBOX[0] - 0.00001 <= coords[0] <= BBOX[2] + 0.00001 and BBOX[1] - 0.00001 <= coords[1] <= BBOX[3] + 0.00001
    return all(coordinates_valid(x) for x in coords)

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pbf", type=pathlib.Path)
    ap.add_argument("--snapshot", required=True, help="Date from source Last-Modified")
    ap.add_argument("--output", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1] / "transitsense/web/basemap")
    args = ap.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = args.pbf.resolve()
    file = out / "hyderabad.geojson"
    counts = collections.Counter()
    classes = collections.Counter()
    seen_places = set()
    skipped = 0
    # Deterministic layer order, independent GDAL OSM readers for each layer.
    with tempfile.TemporaryDirectory(prefix="ts-osm-convert-") as tmp:
        work = pathlib.Path(tmp)
        config = work / "osmconf.ini"
        config.write_text(CONFIG, encoding="utf8")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            result = dict(executor.map(lambda layer: extract(source, config, work, layer), WHERE))
        with file.open("w", encoding="utf8") as stream:
            stream.write('{"type":"FeatureCollection","features":[')
            for layer in ("multipolygons", "lines", "points"):
                with result[layer].open(encoding="utf8") as src:
                    for line in src:
                        f = json.loads(line.lstrip("\x1e"))
                        p = f["properties"]
                        g = f["geometry"]
                        typed = classify(layer, p)
                        if not typed or not g or g["type"] not in {"Point", "LineString", "MultiLineString", "Polygon", "MultiPolygon"} or not coordinates_valid(g.get("coordinates")):
                            skipped += 1
                            continue
                        kind, cls = typed
                        props = {"kind": kind, "class": cls}
                        name = public_name(p)
                        if kind == "place":
                            if not name:
                                continue
                            key = (name.casefold(), round(g["coordinates"][0], 4), round(g["coordinates"][1], 4))
                            if key in seen_places:
                                continue
                            seen_places.add(key)
                        if name and (kind != "road" or cls in MAIN_ROADS):
                            props["name"] = name
                        feature = {"type": "Feature", "properties": props, "geometry": g}
                        if counts:
                            stream.write(",")
                        stream.write(json.dumps(feature, ensure_ascii=False, separators=(",", ":")))
                        counts[kind] += 1
                        classes[f"{kind}:{cls}"] += 1
            stream.write("]}\n")
    def sha(p):
        with p.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    metadata = {
        "source": SOURCE_URL, "source_snapshot_last_modified_utc": args.snapshot,
        "source_size_bytes": source.stat().st_size, "source_sha256": sha(source),
        "license": "Open Data Commons Open Database License (ODbL) 1.0",
        "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
        "attribution": "© OpenStreetMap contributors", "copyright_url": "https://www.openstreetmap.org/copyright",
        "bbox_wgs84": BBOX, "coordinate_precision_decimal_places": 5,
        "geometry_simplification_degrees": {"lines": .000025, "polygons": .00005},
        "feature_filter": "Selected public street classes, rail, waterways, public green/land use, named places; no building/house address or author tags. Named service roads only; minor footpaths omitted.",
        "feature_counts": dict(counts), "class_counts": dict(classes), "skipped_invalid": skipped,
        "output_size_bytes": file.stat().st_size, "output_sha256": sha(file),
        "generator": "scripts/build_offline_basemap.py",
        "limits": "Dated geographic context, not a current navigational/traffic or live transit source; coverage clipped to bbox.",
    }
    (out / "SOURCE.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    print(json.dumps(metadata, indent=2, ensure_ascii=False))
    print(file)
if __name__ == "__main__":
    main()
