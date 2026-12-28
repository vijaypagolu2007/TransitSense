#!/usr/bin/env python3
"""Group unnamed road fragments from the ODbL standalone map database.
Preserves every coordinate of every road fragment without inventing connections.
The grouped features are spatially localized for map rendering.
"""
from __future__ import annotations
import argparse, collections, hashlib, json, math, os, pathlib

CELL_DEG = .025
MAX_SEGMENTS = 1000

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def compact(root: pathlib.Path):
    src = root / "hyderabad.geojson"
    mf = root / "SOURCE.json"
    meta = json.loads(mf.read_text(encoding="utf-8"))
    if meta.get("grouping"):
        raise ValueError("Already compacted")
    fc = json.loads(src.read_text(encoding="utf-8"))
    original_counts = collections.Counter(f["properties"]["kind"] for f in fc["features"])
    output = []
    buckets = collections.defaultdict(list)
    grouped_fragments = 0
    for f in fc["features"]:
        p, g = f["properties"], f["geometry"]
        if p.get("kind") != "road" or p.get("name") or g["type"] not in ("LineString", "MultiLineString"):
            output.append(f)
            continue
        segments = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        for seg in segments:
            # Use the segment's first endpoint for local grouping. No joining,
            # simplifying, deleting or rearranging vertices occurs here.
            key = (p["class"], math.floor((seg[0][0] - 78.2) / CELL_DEG), math.floor((seg[0][1] - 17.2) / CELL_DEG))
            buckets[key].append(seg)
            grouped_fragments += 1
    for (cls, x, y), segs in sorted(buckets.items()):
        for begin in range(0, len(segs), MAX_SEGMENTS):
            output.append({
                "type": "Feature",
                "properties": {"kind": "road", "class": cls},
                "geometry": {"type": "MultiLineString", "coordinates": segs[begin:begin+MAX_SEGMENTS]}
            })
    # Validate the count of road line fragments, independent of grouping.
    def segments(fc):
        return sum(1 if f["geometry"]["type"] == "LineString" else len(f["geometry"]["coordinates"])
                   for f in fc if f["properties"]["kind"] == "road")
    assert segments(fc["features"]) == segments(output)
    compacted = src.with_suffix(".geojson.compact")
    with compacted.open("w", encoding="utf-8") as stream:
        json.dump({"type":"FeatureCollection","features":output}, stream, ensure_ascii=False, separators=(",",":"))
        stream.write("\n")
    counts = collections.Counter(f["properties"]["kind"] for f in output)
    classes = collections.Counter(f'{f["properties"]["kind"]}:{f["properties"]["class"]}' for f in output)
    meta["original_feature_counts"] = dict(original_counts)
    meta["original_class_counts"] = meta["class_counts"]
    meta["uncompacted_size_bytes"] = src.stat().st_size
    meta["uncompacted_sha256"] = digest(src)
    meta["feature_counts"] = dict(counts)
    meta["class_counts"] = dict(classes)
    meta["grouping"] = {
        "description": "Unnamed original road line fragments grouped by class and spatial cell into MultiLineString; no vertex deletion or invented connections.",
        "cell_degrees": CELL_DEG, "maximum_fragments_per_feature": MAX_SEGMENTS,
        "full_road_fragments_retained": segments(output),
        "grouped_unnamed_fragments": grouped_fragments,
    }
    meta["output_size_bytes"] = compacted.stat().st_size
    meta["output_sha256"] = digest(compacted)
    tmp = mf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    os.replace(compacted, src)
    os.replace(tmp, mf)
    print(json.dumps(meta["grouping"]))
    print("Uncompacted:", meta["uncompacted_size_bytes"], "bytes; compacted:", meta["output_size_bytes"], "bytes")
    print("Original counts:", dict(original_counts), "Compacted:", dict(counts))
if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--output", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[1] / "transitsense/web/basemap")
    compact(ap.parse_args().output)
