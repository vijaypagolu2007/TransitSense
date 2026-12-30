"""Read-only, honest map geometry derived from exact static GTFS stop sequences."""
from __future__ import annotations
import math
import unicodedata
from .live import BBOX

MAX_GEOMETRY_POINTS = 256
SCHEMATIC_NOTE = "Published route shape unavailable or unverified; only actual indexed stops are shown. No connecting line, walking directions, or live trajectory is inferred."
NEARBY_NOTE = "Straight-line distance to indexed stops, not walking distance or an accessible walking route. Select an exact stop."


def valid_coords(lat, lon):
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and math.isfinite(lat) and math.isfinite(lon)
            and -90 <= lat <= 90 and -180 <= lon <= 180)


def inside_bbox(lat, lon):
    return valid_coords(lat, lon) and BBOX[0] <= lat <= BBOX[1] and BBOX[2] <= lon <= BBOX[3]


def leg_geometry(conn, leg):
    """Return actual indexed coordinates only if the exact leg's identity is consistent."""
    try:
        begin, end = leg['from_sequence'], leg['to_sequence']
        if type(begin) is not int or type(end) is not int or begin >= end:
            return None
        trip = conn.execute('SELECT route_id,direction_id FROM trips WHERE trip_id=?', (leg['trip_id'],)).fetchone()
        if not trip or trip[0] != leg['route_id']:
            return None
        if trip[1] is not None and (type(trip[1]) is not int or trip[1] not in (0, 1)):
            return None
        if 'direction_id' in leg and (type(leg['direction_id']) is not type(trip[1])
                                      or leg['direction_id'] != trip[1]):
            return None
        rows = list(conn.execute('SELECT st.sequence,st.stop_id,s.name,s.lat,s.lon FROM stop_times st '
                                 'LEFT JOIN stops s ON s.stop_id=st.stop_id '
                                 'WHERE st.trip_id=? AND st.sequence BETWEEN ? AND ? ORDER BY st.sequence LIMIT ?',
                                 (leg['trip_id'], begin, end, MAX_GEOMETRY_POINTS + 1)))
        if (not 2 <= len(rows) <= MAX_GEOMETRY_POINTS or rows[0][0] != begin or rows[-1][0] != end
                or rows[0][1] != leg['from_stop_id'] or rows[-1][1] != leg['to_stop_id']):
            return None
        points = []
        prior = None
        for seq, sid, name, lat, lon in rows:
            if (type(seq) is not int or (prior is not None and seq <= prior)
                    or not isinstance(sid, str) or not isinstance(name, str) or not valid_coords(lat, lon)):
                return None
            points.append({'sequence':seq,'stop_id':sid,'name':name,'lat':lat,'lon':lon})
            prior = seq
        return {'type':'stop_sequence_schematic','points':points,'note':SCHEMATIC_NOTE}
    except (KeyError, TypeError):
        return None


def distance_m(lat, lon, target_lat, target_lon):
    """Great-circle distance, rounded to nearest metre; no walking path."""
    a, b = math.radians(lat), math.radians(target_lat)
    dlat, dlon = b-a, math.radians(target_lon-lon)
    h = math.sin(dlat/2)**2 + math.cos(a)*math.cos(b)*math.sin(dlon/2)**2
    return round(6371008.8 * 2 * math.asin(math.sqrt(min(1., max(0., h)))))


def nearby_stops(conn, lat, lon, limit=5, *, radius_m=None):
    if not inside_bbox(lat, lon) or type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError('Invalid location or result limit.')
    # Exclude station parents without actual stop-time records; a planner can
    # use the returned exact IDs. Distances are based on actual indexed coords.
    sql = 'SELECT s.stop_id,s.name,s.lat,s.lon,s.parent_station,s.location_type FROM stops s WHERE '
    params = ()
    if radius_m is not None:
        # The departure board accepts exact boarding points, never station parents.
        dy = (radius_m + 2) / 110_500
        dx = dy / math.cos(math.radians(lat))
        sql += 'COALESCE(s.location_type,0)=0 AND s.lat BETWEEN ? AND ? AND s.lon BETWEEN ? AND ? AND '
        params = (lat-dy, lat+dy, lon-dx, lon+dx)
    rows = conn.execute(sql + 'EXISTS(SELECT 1 FROM stop_times st WHERE st.stop_id=s.stop_id)', params)
    candidates = []
    for sid, name, slat, slon, parent, loc in rows:
        if not valid_coords(slat, slon):
            continue
        distance = distance_m(lat,lon,slat,slon)
        if radius_m is not None and (distance > radius_m or not inside_bbox(slat, slon)
                or not isinstance(sid, str) or not sid.strip() or len(sid) > 256
                or any(unicodedata.category(c).startswith("C") for c in sid)):
            continue
        candidates.append({'stop_id':sid,'name':name or 'Indexed stop','lat':slat,'lon':slon,'parent_station':parent,
                           'location_type':loc,'distance_m':distance})
    candidates.sort(key=lambda s:(s['distance_m'],s['name'],s['stop_id']))
    return candidates[:limit]
