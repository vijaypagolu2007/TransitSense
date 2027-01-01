"""Validate a trusted local graph route; never infer graph connectivity from coordinates."""
from __future__ import annotations
import math,re
from . import walking
from .map_geometry import inside_bbox

MAX_WALK_M=1800
MAX_SNAP_M=30
MAX_PATH_POINTS=4096
NOTE=('Mapped OSM walking path only. The displayed distance and walking time exclude the '
      'straight-line offsets at either end; those gaps, entrances, crossing conditions, '
      'accessibility and current closures are not verified.')


def _point(value):
    if not isinstance(value,dict):return None
    lat,lon=value.get('lat'),value.get('lon')
    return (float(lat),float(lon)) if inside_bbox(lat,lon) else None


def _source(raw,graph_digest):
    if not isinstance(graph_digest,str) or not re.fullmatch('[0-9a-f]{64}',graph_digest):return None
    ev=raw.get('evidence')
    if not isinstance(ev,dict):return None
    base={k:ev.get(k) for k in ('source','snapshot','sha256','attribution','license_url')}
    if (base['source']!=walking.SOURCE or base['sha256']!=graph_digest or base['attribution']!=walking.ATTRIBUTION or base['license_url']!=walking.LICENSE_URL
            or not isinstance(base['snapshot'],str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',base['snapshot'])):return None
    proof=walking._base_metadata()|base
    if graph_digest!=walking.SOURCE_SHA256:
        for k in ('snapshot_basis','retrieved_at'):
            value=ev.get(k)
            if not isinstance(value,str) or not 1<=len(value)<=64:return None
            if k=='retrieved_at' and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z', value):return None
            proof[k]=value
    if not walking._valid_metadata(proof):return None
    if 'walking_speed_mps' in ev and (type(ev['walking_speed_mps']) not in (int,float) or ev['walking_speed_mps']!=walking.WALK_MPS):return None
    return base


def validate_path(raw,point,stop,graph_digest,*,maximum=MAX_WALK_M,
                  origin_limit=MAX_SNAP_M,destination_limit=MAX_SNAP_M):
    """Allowlist a WalkingGraph.route result, with bounded geometry and honest endpoint gaps.

    The caller must supply the trusted local graph's result and digest. Path
    coordinates alone do not establish connected, directed graph edges.
    """
    try:
        if not isinstance(raw,dict) or raw.get('type')!='osm_pedestrian_path':return None
        start,end=_point(point),_point(stop)
        if start is None or end is None:return None
        path=raw.get('path')
        if not isinstance(path,list) or not 2<=len(path)<=MAX_PATH_POINTS:return None
        nodes=[_point(p) for p in path]
        if any(p is None for p in nodes):return None
        fields=('distance_m','estimated_seconds','origin_snap_m','destination_snap_m')
        vals=[raw.get(k) for k in fields]
        if any(type(v) is not int or v<0 for v in vals):return None
        distance,seconds,origin_gap,dest_gap=vals
        if not (0 < maximum <= walking.MAX_DISTANCE_M and 0 <= origin_limit <= walking.MAX_SNAP_M
                and 0 <= destination_limit <= walking.MAX_SNAP_M):
            return None
        if distance<=0 or seconds<=0 or origin_gap>origin_limit or dest_gap>destination_limit:return None
        a,b=walking.distance_m(start,nodes[0]),walking.distance_m(nodes[-1],end)
        if a>origin_limit or b>destination_limit or abs(a-origin_gap)>.51 or abs(b-dest_gap)>.51:return None
        if distance+.51<walking.distance_m(nodes[0],nodes[-1]):return None
        # Graph builder uses great-circle edge lengths; _search validates
        # each stored edge within .02 m. Geometry consistency is necessary,
        # never sufficient to infer directed graph connectivity.
        segments=[walking.distance_m(x,y) for x,y in zip(nodes,nodes[1:])]
        if any(not math.isfinite(x) or x<=0 or x>5000 for x in segments):return None
        total=math.fsum(segments);tolerance=.02*len(segments)
        # Apply the bound once to the unrounded path and actual gaps.
        if total+a+b > maximum+1e-6:return None
        lo=max(0.,distance-.51,total-tolerance-1e-6)
        hi=min(distance+.51,total+tolerance+1e-6,maximum-a-b)
        if lo>hi+1e-6:return None
        lower_seconds=math.ceil(max(0.,lo+a+b-1e-6)/walking.WALK_MPS)
        upper_seconds=math.ceil((hi+a+b+1e-6)/walking.WALK_MPS)
        if not lower_seconds<=seconds<=upper_seconds:return None
        evidence=_source(raw,graph_digest)
        if evidence is None:return None
        return {'type':'osm_pedestrian_path','path':[{'lat':lat,'lon':lon} for lat,lon in nodes],
                'mapped_distance_m':distance,'mapped_walk_seconds':math.ceil(distance/walking.WALK_MPS),
                'origin_snap_m':origin_gap,'destination_snap_m':dest_gap,'evidence':evidence,'note':NOTE}
    except (AttributeError,ValueError,TypeError,KeyError,OverflowError):return None
