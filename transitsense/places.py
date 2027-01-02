"""Offline public named-place search over the bundled, attributed OSM extract.

This is a small named-feature gazetteer, not address geocoding or routing.
Area anchors are representative interior points, not entrances or access paths.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from .map_geometry import inside_bbox, valid_coords, distance_m
from .live import BBOX

DATA_PATH = Path(__file__).resolve().parent / "web" / "basemap" / "hyderabad.geojson"
# Only this audited compact GeoJSON has the exact feature layout used below.
_BUNDLED_DIGEST = "afb88ee4c46e6c76f6d55c638c4a278930d495a5afe8c7b87ea2953b54765d30"
SOURCE_DATE = "2026-12-25"
SOURCE = "OpenStreetMap"
ATTRIBUTION = "© OpenStreetMap contributors"
PLACE_SEARCH_NOTE = (
    "Offline named public features from the bundled OpenStreetMap snapshot (25 Dec 2026); "
    "coverage is incomplete. Area coordinates are representative points, not entrances, "
    "addresses or walking routes. Select a nearby indexed stop explicitly; distances are straight-line."
)
MAX_QUERY = 120
MAX_LIMIT = 20
MAX_DATA_BYTES = 64 * 1024 * 1024
MAX_FEATURES = 250_000
MAX_RING_POINTS = 100_000
DEDUPE_DISTANCE_M = 120

# Explicit public-place allowlists. Never expose road segments, rail lines,
# residential land-use names, construction plots, private addresses, or houses.
POINT_CLASSES = frozenset({
    "city", "town", "suburb", "borough", "quarter", "neighbourhood", "village",
    "hamlet", "locality", "bus_station", "university", "hospital", "cinema",
    "memorial", "monument", "theatre", "library", "attraction", "museum",
    "townhall", "viewpoint", "gallery", "theme_park", "castle",
})
AREA_CLASSES = {
    "water": frozenset({"lake", "pond", "waterbody", "reservoir", "river", "moat"}),
    "park": frozenset({"park", "garden", "recreation_ground", "nature_reserve", "forest",
                        "wood", "golf_course", "cemetery", "meadow", "grassland"}),
    "urban": frozenset({"airport", "railway", "commercial", "retail"}),
}
CLASS_PRIORITY = {
    "city": 0, "town": 1, "suburb": 2, "borough": 2, "attraction": 3,
    "museum": 3, "monument": 3, "park": 3, "lake": 3, "garden": 3,
    "university": 4, "bus_station": 4, "airport": 4, "railway": 4,
    "neighbourhood": 5, "quarter": 5, "village": 6,
}


class PlaceDataUnavailable(RuntimeError):
    """Bundled named-feature data was missing or could not be validated."""


@dataclass(frozen=True, slots=True)
class _Place:
    name: str
    key: str
    lat: float
    lon: float
    kind: str
    coordinate_basis: str

    def result(self) -> dict:
        return {
            "name": self.name,
            "lat": self.lat,
            "lon": self.lon,
            "kind": self.kind,
            "source": SOURCE,
            "source_date": SOURCE_DATE,
            "coordinate_basis": self.coordinate_basis,
        }


def _key(value: str) -> str:
    """Unicode-aware casefolding; keep combining marks (including Indic scripts)."""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join("".join(c if unicodedata.category(c)[0] in "LMN" else " "
                             for c in normalized).split())


def _safe_name(value) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 160:
        return None
    # The dataset supplies plain display text, never HTML or invisible controls.
    if any(unicodedata.category(c)[0] == "C" for c in value) or any(c in "<>" for c in value):
        return None
    name = " ".join(value.split())
    return name if _key(name) else None


def _point(raw) -> tuple[float, float] | None:
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        return None
    lon, lat = raw[:2]
    try:
        if not valid_coords(lat, lon):
            return None
    except OverflowError:
        return None
    return float(lon), float(lat)


def _ring(raw) -> list[tuple[float, float]] | None:
    if not isinstance(raw, list) or not 4 <= len(raw) <= MAX_RING_POINTS:
        return None
    points = [_point(c) for c in raw]
    if any(c is None for c in points):
        return None
    if points[0] != points[-1]:
        points.append(points[0])
    return points


def _contains(ring, x: float, y: float) -> bool:
    inside = False
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def _polygon_anchor(raw) -> tuple[float, float, float] | None:
    """Find an interior coordinate for a polygon (honours holes), not an access point."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 1_000:
        return None
    rings = [_ring(ring) for ring in raw]
    if any(ring is None for ring in rings):
        return None
    outer, *holes = rings
    origin_x, origin_y = outer[0]
    area2 = weighted_x = weighted_y = 0.0
    # Translate near the origin to retain precision for tiny geometries.
    for (ax, ay), (bx, by) in zip(outer, outer[1:]):
        ax -= origin_x
        ay -= origin_y
        bx -= origin_x
        by -= origin_y
        cross = ax * by - bx * ay
        area2 += cross
        weighted_x += (ax + bx) * cross
        weighted_y += (ay + by) * cross
    if abs(area2) < 1e-15:
        return None

    def valid_anchor(x, y):
        return inside_bbox(y, x) and _contains(outer, x, y) and not any(
            _contains(hole, x, y) for hole in holes
        )

    x = origin_x + weighted_x / (3 * area2)
    y = origin_y + weighted_y / (3 * area2)
    if valid_anchor(x, y):
        return x, y, abs(area2)

    # Concave polygons or holes may contain no centroid. Search long
    # interior scanline intervals; retain actual in-polygon geography.
    lo = max(BBOX[0], min(p[1] for p in outer))
    hi = min(BBOX[1], max(p[1] for p in outer))
    if hi <= lo:
        return None
    best = None
    for fraction in (0.5, 0.25, 0.75, 0.125, 0.375, 0.625, 0.875):
        y = lo + (hi - lo) * fraction
        intersections = []
        for ring in rings:
            for (ax, ay), (bx, by) in zip(ring, ring[1:]):
                if (ay > y) != (by > y):
                    intersections.append(ax + (y - ay) * (bx - ax) / (by - ay))
        intersections.sort()
        for first, last in zip(intersections[::2], intersections[1::2]):
            first, last = max(first, BBOX[2]), min(last, BBOX[3])
            if last <= first:
                continue
            x = (first + last) / 2
            if valid_anchor(x, y) and (best is None or last-first > best[0]):
                best = (last-first, x, y)
    return (best[1], best[2], abs(area2)) if best is not None else None


def _feature_place(feature) -> _Place | None:
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        return None
    props, geo = feature.get("properties"), feature.get("geometry")
    if not isinstance(props, dict) or not isinstance(geo, dict):
        return None
    kind, cls = props.get("kind"), props.get("class")
    name = _safe_name(props.get("name"))
    if name is None or not isinstance(kind, str) or not isinstance(cls, str):
        return None
    typ, raw = geo.get("type"), geo.get("coordinates")
    if not isinstance(typ, str):
        return None
    if kind == "place" and cls in POINT_CLASSES and typ == "Point":
        anchor = _point(raw)
        if anchor is None:
            return None
        lon, lat = anchor
        basis = "source_point"
    elif kind in AREA_CLASSES and cls in AREA_CLASSES[kind] and typ in {"Polygon", "MultiPolygon"}:
        if typ == "Polygon":
            anchor = _polygon_anchor(raw)
        else:
            if not isinstance(raw, list) or not 1 <= len(raw) <= 1_000:
                return None
            candidates = [p for poly in raw if (p := _polygon_anchor(poly)) is not None]
            anchor = max(candidates, key=lambda p: p[2], default=None)
        if anchor is None:
            return None
        lon, lat, _area = anchor
        # Preserve the verified interior point; avoid rounding it across a
        # boundary, and do not call it an entrance or an exact address.
        basis = "representative_point"
    else:
        return None
    if not inside_bbox(lat, lon):
        return None
    return _Place(name, _key(name), lat, lon, cls, basis)


def _priority(place: _Place):
    return (CLASS_PRIORITY.get(place.kind, 7), place.coordinate_basis != "source_point",
            place.name.casefold(), place.lat, place.lon)


def _place_features(raw: bytes):
    """Skip unrelated road, rail and unnamed geometry on a cold lookup."""
    text = raw.decode("utf-8")
    if sha256(raw).hexdigest() == _BUNDLED_DIGEST:
        # The pinned map has properties before geometry. Decode properties
        # with the standard JSON decoder, then only eligible whole features.
        # All names, classes, points, polygons and holes still pass through
        # _feature_place. Any other input uses the full validator below.
        decoder = json.JSONDecoder()
        prefix = '{"type":"Feature","properties":'
        for match in re.finditer(re.escape(prefix), text):
            props, _ = decoder.raw_decode(text, match.end())
            kind = props.get("kind")
            if props.get("name") and (kind == "place" or kind in AREA_CLASSES):
                yield decoder.raw_decode(text, match.start())[0]
        return
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise PlaceDataUnavailable("Bundled named-place data is invalid.")
    features = data.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= MAX_FEATURES:
        raise PlaceDataUnavailable("Bundled named-place data is invalid.")
    yield from features


@lru_cache(maxsize=2)
def _read_catalog(path: Path, signature: tuple[int, int]) -> tuple[_Place, ...]:
    # File size and mtime are part of the cache key, so missing/replaced data
    # cannot silently return a stale set of previous results.
    try:
        features = _place_features(path.read_bytes())
        places = [p for feature in features if (p := _feature_place(feature)) is not None]
    except (OSError, UnicodeError, ValueError, RecursionError) as exc:
        raise PlaceDataUnavailable("Bundled named-place data is unavailable.") from exc
    if not places:
        raise PlaceDataUnavailable("Bundled named-place data contains no supported features.")
    # Nearby duplicate names are often an OSM point and an area describing
    # the same site. Preserve same-name, geographically distinct results.
    groups: dict[str, list[_Place]] = {}
    for p in sorted(places, key=_priority):
        existing = groups.setdefault(p.key, [])
        if not any(distance_m(p.lat, p.lon, previous.lat, previous.lon) <=
                   (300 if p.coordinate_basis != previous.coordinate_basis else DEDUPE_DISTANCE_M)
                   for previous in existing):
            existing.append(p)
    return tuple(p for group in groups.values() for p in group)


def _catalog() -> tuple[_Place, ...]:
    path = Path(DATA_PATH)
    try:
        stat = path.stat()
        if not path.is_file() or not 1 <= stat.st_size <= MAX_DATA_BYTES:
            raise PlaceDataUnavailable("Bundled named-place data is unavailable.")
        return _read_catalog(path, (stat.st_mtime_ns, stat.st_size))
    except OSError as exc:
        raise PlaceDataUnavailable("Bundled named-place data is unavailable.") from exc


def _match(query: str, name: str) -> int | None:
    if query == name:
        return 0
    if query.replace(" ", "") == name.replace(" ", ""):
        return 1
    if name.startswith(query + " "):
        return 2
    if " " + query + " " in " " + name + " ":
        return 3
    if name.startswith(query):
        return 4
    tokens, words = query.split(), name.split()
    if len(tokens) > 1 and all(len(q) >= 2 and any(w.startswith(q) for w in words) for q in tokens):
        return 5
    if query in name:
        return 6
    return None


def _validated_query(query: str, limit: int) -> str:
    """Shared bounded validation and normalization for local point catalogs."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("Invalid place result limit.")
    if not isinstance(query, str) or len(query) > MAX_QUERY:
        raise ValueError("Invalid place search query.")
    if any(unicodedata.category(c)[0] == "C" for c in query) or any(c in "<>" for c in query):
        raise ValueError("Invalid place search query.")
    return _key(query)


def search_places(query: str, limit: int = 10) -> list[dict]:
    """Search named public map features without network requests or storage."""
    q = _validated_query(query, limit)
    if len(q) < 2:
        return []
    matches = []
    for p in _catalog():
        rank = _match(q, p.key)
        if rank is not None:
            matches.append((rank, _priority(p), len(p.key), p))
    matches.sort(key=lambda item: item[:3])
    return [p.result() for _, _, _, p in matches[:limit]]
